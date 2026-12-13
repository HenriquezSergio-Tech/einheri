// Rendering of untrusted assistant output. Two layers:
//  1. markdown-it with html: false, so raw HTML in model output is escaped as text;
//  2. DOMPurify over the result, as a second line of defense.
// Markdown images are never rendered as <img>: a prompt-injected image URL could carry
// data to a remote server. They become plain text, and the CSP (img-src 'self' data:)
// blocks remote images even if one slipped through.
import DOMPurify from "dompurify";
import MarkdownIt from "markdown-it";

const md = new MarkdownIt({ html: false, linkify: true, typographer: false });

md.renderer.rules.image = (tokens, idx) => {
  const token = tokens[idx];
  const alt = token?.content ?? "";
  const src = token?.attrGet("src") ?? "";
  return md.utils.escapeHtml(`[image: ${alt || "untitled"}] ${src}`.trim());
};

const SAFE_URL = /^(?:https?:|mailto:|#)/i;

const purify = DOMPurify();
purify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    const href = node.getAttribute("href") ?? "";
    if (!SAFE_URL.test(href)) {
      node.removeAttribute("href");
    } else {
      node.setAttribute("rel", "noopener noreferrer");
      node.setAttribute("target", "_blank");
    }
  }
});

const PURIFY_CONFIG = {
  ALLOWED_URI_REGEXP: SAFE_URL,
  FORBID_TAGS: ["img", "style", "form", "input", "button", "textarea", "select", "iframe", "svg", "math"],
  FORBID_ATTR: ["style", "srcset", "src", "action", "formaction"],
  ALLOW_DATA_ATTR: false,
  ADD_ATTR: ["target"],
};

/** Sanitize an HTML string. Exported for tests; use renderMarkdown for model output. */
export function sanitize(html: string): string {
  return purify.sanitize(html, PURIFY_CONFIG) as string;
}

/** Markdown to sanitized HTML, safe to assign to an element's innerHTML. */
export function renderMarkdown(text: string): string {
  return sanitize(md.render(text));
}

/** Highlight code blocks inside an already-rendered element. Loads highlight.js lazily. */
export async function highlightCode(root: HTMLElement): Promise<void> {
  const blocks = root.querySelectorAll<HTMLElement>("pre code");
  if (blocks.length === 0) return;
  const { highlightBlock } = await import("./highlight");
  blocks.forEach((block) => highlightBlock(block));
}
