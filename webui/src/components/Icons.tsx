// Inline SVG icons (no external requests, no inline styles).
const base = { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", focusable: "false" } as const;

export const IconPlus = () => (<svg {...base}><path d="M12 5v14M5 12h14" /></svg>);
export const IconSend = () => (<svg {...base}><path d="M5 12h13M13 6l6 6-6 6" /></svg>);
export const IconStop = () => (<svg {...base}><rect x="7" y="7" width="10" height="10" rx="1.5" /></svg>);
export const IconPencil = () => (<svg {...base}><path d="M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4" /></svg>);
export const IconTrash = () => (<svg {...base}><path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" /></svg>);
export const IconSun = () => (<svg {...base}><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>);
export const IconMoon = () => (<svg {...base}><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" /></svg>);
export const IconMenu = () => (<svg {...base}><path d="M4 7h16M4 12h16M4 17h16" /></svg>);

/** Einheri mark: a shield-like ring crossed by a rising stroke. */
export const Mark = () => (
  <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true" focusable="false" class="mark">
    <circle cx="16" cy="16" r="13" fill="none" stroke="currentColor" stroke-width="2.4" />
    <path d="M16 6v20M10 12l6-6 6 6" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
  </svg>
);
