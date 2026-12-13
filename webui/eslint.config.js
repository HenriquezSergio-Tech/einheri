import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["node_modules/", "../src/"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    rules: {
      // Untrusted text reaches the DOM only through src/markdown.ts (sanitized) or as text.
      "no-restricted-properties": [
        "error",
        { property: "innerHTML", message: "Use textContent, or render through markdown.ts." },
        { property: "outerHTML", message: "Use textContent, or render through markdown.ts." },
        { property: "insertAdjacentHTML", message: "Not allowed: see markdown.ts." },
        { object: "document", property: "write", message: "Not allowed." },
      ],
      "no-restricted-syntax": [
        "error",
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: "Only components/Markdown.tsx may set HTML, and only sanitized HTML.",
        },
        { selector: "CallExpression[callee.name='eval']", message: "Not allowed." },
      ],
    },
  },
  {
    files: ["src/components/Markdown.tsx"],
    rules: { "no-restricted-syntax": "off" },
  },
);
