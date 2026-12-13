"""Verify Einheri wheel and sdist artifacts before upload or release.

Usage: python scripts/verify-dist.py [DIST_DIR]

Uses only the standard library. Checks names and versions against pyproject.toml,
required package metadata, required files, and the absence of local state, caches,
secrets, tests, and model artifacts. Also checks the built WebUI: index.html, its
content-hashed assets, the third-party license file, and that index.html loads nothing
inline or from another origin (the UI's CSP has no 'unsafe-inline').
"""

from __future__ import annotations

import re
import sys
import tarfile
import tomllib
import zipfile
from email.parser import Parser
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_SUFFIXES = (
    ".pyc",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".gguf",
    ".safetensors",
    ".whl",
)
FORBIDDEN_PARTS = {
    "__pycache__",
    ".venv",
    ".pytest_cache",
    ".ruff_cache",
    ".git",
    ".github",
    "tests",
    "dist",
    "node_modules",
}
FORBIDDEN_NAMES = {".env", "litellm.config.yaml"}
# Front-end sources and source maps belong in the sdist only, never in the wheel.
WHEEL_FORBIDDEN_SUFFIXES = (".map", ".ts", ".tsx")
WEBUI_STATIC = "einheri/webui/static"
HASHED_ASSET = re.compile(r"^[A-Za-z0-9_.-]+-[A-Za-z0-9_-]{8,}\.(js|css)$")


def main(argv: list[str]) -> int:
    dist = Path(argv[1]) if len(argv) > 1 else ROOT / "dist"
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    name = project["name"]
    version = project["version"]
    errors: list[str] = []

    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    expected_wheel = f"{name}-{version}-py3-none-any.whl"
    expected_sdist = f"{name}-{version}.tar.gz"
    if [path.name for path in wheels] != [expected_wheel]:
        errors.append(f"expected exactly {expected_wheel}, found {[p.name for p in wheels]}")
    if [path.name for path in sdists] != [expected_sdist]:
        errors.append(f"expected exactly {expected_sdist}, found {[p.name for p in sdists]}")
    if errors:
        return _report(errors)

    errors.extend(_check_wheel(wheels[0], name, version, project))
    errors.extend(_check_sdist(sdists[0], name, version))
    return _report(errors)


def _check_wheel(path: Path, name: str, version: str, project: dict) -> list[str]:
    errors: list[str] = []
    with zipfile.ZipFile(path) as archive:
        members = archive.namelist()
        dist_info = f"{name}-{version}.dist-info"
        for required in (
            f"{name}/__init__.py",
            f"{name}/cli/main.py",
            f"{dist_info}/METADATA",
            f"{dist_info}/entry_points.txt",
            f"{dist_info}/licenses/LICENSE",
        ):
            if required not in members:
                errors.append(f"wheel is missing {required}")
        errors.extend(_forbidden(path.name, members, WHEEL_FORBIDDEN_SUFFIXES))
        errors.extend(
            _check_webui(
                "wheel",
                WEBUI_STATIC,
                set(members),
                lambda name: archive.read(name).decode("utf-8"),
            )
        )
        if f"{dist_info}/METADATA" in members:
            metadata = Parser().parsestr(archive.read(f"{dist_info}/METADATA").decode())
            expected = {
                "Name": name,
                "Version": version,
                "License-Expression": project["license"],
                "Requires-Python": project["requires-python"],
                "Summary": project["description"],
            }
            for field, value in expected.items():
                if metadata.get(field) != value:
                    errors.append(f"wheel METADATA {field}={metadata.get(field)!r}, want {value!r}")
            if not (metadata.get_payload() or "").strip():
                errors.append("wheel METADATA has no long description (README)")
        if f"{dist_info}/entry_points.txt" in members:
            entry_points = archive.read(f"{dist_info}/entry_points.txt").decode()
            for script, target in project.get("scripts", {}).items():
                if f"{script} = {target}" not in entry_points:
                    errors.append(f"wheel entry point missing: {script} = {target}")
    return errors


def _check_sdist(path: Path, name: str, version: str) -> list[str]:
    errors: list[str] = []
    prefix = f"{name}-{version}/"
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getnames()
        index_member = f"{prefix}src/{WEBUI_STATIC}/index.html"
        index_html = None
        if index_member in members:
            extracted = archive.extractfile(index_member)
            index_html = extracted.read().decode("utf-8") if extracted else None
    for member in members:
        if not (member == prefix.rstrip("/") or member.startswith(prefix)):
            errors.append(f"sdist member outside {prefix}: {member}")
    relative = [member[len(prefix) :] for member in members if member.startswith(prefix)]
    for required in (
        "LICENSE",
        "README.md",
        "pyproject.toml",
        "PKG-INFO",
        "src/einheri/__init__.py",
        "webui/.nvmrc",
        "webui/package.json",
        "webui/package-lock.json",
    ):
        if required not in relative:
            errors.append(f"sdist is missing {required}")
    errors.extend(_forbidden(path.name, relative))
    errors.extend(
        _check_webui(
            "sdist",
            f"src/{WEBUI_STATIC}",
            set(relative),
            lambda _name: index_html or "",
        )
    )
    return errors


class _IndexScan(HTMLParser):
    """Collect asset references and anything the UI's CSP would refuse."""

    def __init__(self) -> None:
        super().__init__()
        self.references: list[str] = []
        self.problems: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        for name, _value in attrs:
            if name == "style" or name.startswith("on"):
                self.problems.append(f"inline {name}= attribute on <{tag}>")
        if tag == "style":
            self.problems.append("inline <style> element")
        if tag == "script":
            self._in_script = True
            if not values.get("src"):
                self.problems.append("inline <script> without src")
        for name in ("src", "href"):
            value = values.get(name)
            if value and not (tag == "link" and values.get("rel") == "icon" and value == "data:,"):
                self.references.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script and data.strip():
            self.problems.append("inline script content")


def _check_webui(artifact: str, static: str, members: set[str], read) -> list[str]:
    errors: list[str] = []
    index = f"{static}/index.html"
    for required in (index, f"{static}/THIRD_PARTY_LICENSES.md"):
        if required not in members:
            errors.append(f"{artifact} is missing {required} (build the WebUI before uv build)")
    assets = [
        PurePosixPath(member).name for member in members if member.startswith(f"{static}/assets/")
    ]
    for kind in ("js", "css"):
        if not any(HASHED_ASSET.match(name) and name.endswith(f".{kind}") for name in assets):
            errors.append(f"{artifact} has no content-hashed WebUI .{kind} asset")
    if index not in members:
        return errors
    scan = _IndexScan()
    scan.feed(read(index))
    errors.extend(f"{artifact} {index}: {problem}" for problem in scan.problems)
    for reference in scan.references:
        if not reference.startswith("/ui/") or "//" in reference or ".." in reference:
            errors.append(f"{artifact} {index}: reference outside /ui/: {reference}")
            continue
        target = f"{static}/{reference.removeprefix('/ui/')}"
        if target not in members:
            errors.append(f"{artifact} {index}: {reference} is not in the artifact")
    return errors


def _forbidden(
    artifact: str, members: list[str], extra_suffixes: tuple[str, ...] = ()
) -> list[str]:
    errors = []
    for member in members:
        pure = PurePosixPath(member)
        if (
            member.endswith(FORBIDDEN_SUFFIXES + extra_suffixes)
            or FORBIDDEN_PARTS.intersection(pure.parts)
            or pure.name in FORBIDDEN_NAMES
            or (pure.name.startswith(".env") and pure.name != ".env.example")
        ):
            errors.append(f"{artifact} contains forbidden path: {member}")
    return errors


def _report(errors: list[str]) -> int:
    if errors:
        for error in errors:
            print(f"verify-dist: {error}", file=sys.stderr)
        return 1
    print("verify-dist: wheel and sdist OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
