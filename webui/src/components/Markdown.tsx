import { useEffect, useMemo, useRef } from "preact/hooks";
import { highlightCode, renderMarkdown } from "../markdown";
import { t } from "../strings";

interface Props {
  text: string;
  /** While streaming, skip highlighting and copy buttons; they are added once at the end. */
  final: boolean;
}

/** The only component allowed to set HTML: the input is sanitized by renderMarkdown. */
export function Markdown({ text, final }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const html = useMemo(() => renderMarkdown(text), [text]);

  useEffect(() => {
    const root = ref.current;
    if (root === null || !final) return;
    root.querySelectorAll("pre").forEach((pre) => {
      if (pre.querySelector(".copy-code") !== null) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "copy-code";
      button.textContent = t.copy;
      button.setAttribute("aria-label", t.copyCode);
      button.addEventListener("click", () => {
        const code = pre.querySelector("code")?.textContent ?? "";
        void navigator.clipboard.writeText(code).then(() => {
          button.textContent = t.copied;
          setTimeout(() => (button.textContent = t.copy), 1500);
        });
      });
      pre.append(button);
    });
    void highlightCode(root);
  }, [html, final]);

  return <div class="markdown" ref={ref} dangerouslySetInnerHTML={{ __html: html }} />;
}
