from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from einheri.storage.database import CURRENT_SCHEMA_VERSION
from einheri.version import get_version
from einheri.webui import default_static_dir

# Headings Vite writes for each bundled package: "## name - version (license)".
_BUNDLED_HEADING = re.compile(r"^## (\S+) - (\S+?)(?: \((.+)\))?$")


def artifact_checksums(dist_dir: Path) -> dict[str, str]:
    artifacts = sorted(
        path
        for path in dist_dir.iterdir()
        if path.is_file()
        and not path.name.startswith(".")
        and path.name not in {"SHA256SUMS", "release-manifest.json"}
    )
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in artifacts}


def write_checksums(dist_dir: Path) -> Path:
    checksums = artifact_checksums(dist_dir)
    target = dist_dir / "SHA256SUMS"
    target.write_text(
        "".join(f"{digest}  {filename}\n" for filename, digest in checksums.items()),
        encoding="utf-8",
    )
    return target


def build_sbom(dist_dir: Path, *, webui_static: Path | None = None) -> Path:
    target = dist_dir / "einheri-sbom.cdx.json"
    components: list[dict[str, Any]] = [
        {
            "type": "application",
            "name": "einheri",
            "version": get_version(),
            "purl": f"pkg:pypi/einheri@{get_version()}",
        }
    ]
    for distribution in _runtime_distributions():
        name = distribution.metadata["Name"]
        components.append(
            {
                "type": "library",
                "name": name,
                "version": distribution.version,
                "purl": f"pkg:pypi/{name.lower()}@{distribution.version}",
            }
        )
    components.extend(_bundled_webui_packages(webui_static or default_static_dir()))
    payload = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z"),
            "component": components[0],
        },
        "components": components[1:],
    }
    target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return target


def _runtime_distributions() -> list[metadata.Distribution]:
    seen = {"einheri"}
    pending = ["einheri"]
    result: dict[str, metadata.Distribution] = {}
    while pending:
        package = pending.pop(0)
        try:
            distribution = metadata.distribution(package)
        except metadata.PackageNotFoundError:
            continue
        for requirement in distribution.requires or []:
            if "extra ==" in requirement:
                continue
            name = _requirement_name(requirement)
            if name in seen:
                continue
            seen.add(name)
            pending.append(name)
            try:
                result[name] = metadata.distribution(name)
            except metadata.PackageNotFoundError:
                continue
    return sorted(result.values(), key=lambda item: item.metadata["Name"].lower())


def _bundled_webui_packages(static_dir: Path) -> list[dict[str, Any]]:
    """npm packages compiled into the shipped WebUI assets, from Vite's license file."""
    licenses = static_dir / "THIRD_PARTY_LICENSES.md"
    if not licenses.is_file():
        return []
    components = []
    for line in licenses.read_text(encoding="utf-8").splitlines():
        match = _BUNDLED_HEADING.match(line.strip())
        if match is None:
            continue
        name, version, license_expression = match.groups()
        component: dict[str, Any] = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": f"pkg:npm/{name.replace('@', '%40')}@{version}",
            "properties": [{"name": "einheri:bundled-in", "value": "einheri/webui/static"}],
        }
        if license_expression:
            component["licenses"] = [{"expression": license_expression.strip("()")}]
        components.append(component)
    return sorted(components, key=lambda item: item["name"])


def _requirement_name(requirement: str) -> str:
    head = requirement.split(";", 1)[0].strip()
    match = re.match(r"([A-Za-z0-9_.-]+)", head)
    return (match.group(1) if match else head).lower().replace("_", "-")


def write_release_manifest(
    dist_dir: Path,
    *,
    commit: str | None = None,
    dirty: bool | None = None,
) -> Path:
    checksums = artifact_checksums(dist_dir)
    manifest = {
        "product": "einheri",
        "version": get_version(),
        "commit": commit,
        "dirty": dirty,
        "build_timestamp": datetime.now(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "python_requires": ">=3.12",
        "schema_version": CURRENT_SCHEMA_VERSION,
        "artifacts": [
            {"filename": filename, "sha256": digest}
            for filename, digest in sorted(checksums.items())
        ],
        "sbom": "einheri-sbom.cdx.json" if (dist_dir / "einheri-sbom.cdx.json").exists() else None,
    }
    target = dist_dir / "release-manifest.json"
    target.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Einheri release metadata.")
    parser.add_argument("--dist", default="dist", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--dirty", action="store_true")
    args = parser.parse_args()
    args.dist.mkdir(parents=True, exist_ok=True)
    build_sbom(args.dist)
    write_checksums(args.dist)
    write_release_manifest(args.dist, commit=args.commit, dirty=args.dirty)


if __name__ == "__main__":
    main()
