import type { ReactNode } from "react";

/**
 * One family of navigation and header icons: a 24px grid, a single 1.75px stroke, round ends.
 * They take the colour of the text around them (`currentColor`), so every theme and state works.
 * They are decoration: the button next to them always carries the words.
 */
export type IconName =
  | "studio" | "editor" | "batch" | "convert" | "facesets" | "terminal" | "audit" | "settings"
  | "lite" | "layout" | "effect" | "theme"
  | "swap" | "files" | "queue" | "results";

const PATHS: Record<IconName, ReactNode> = {
  studio: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4" /></>,
  editor: <><circle cx="6" cy="6.5" r="2.5" /><circle cx="6" cy="17.5" r="2.5" /><path d="M8 8l12 9M8 16l12-9" /></>,
  batch: <><path d="M12 3 3 8l9 5 9-5z" /><path d="M3 12.5l9 5 9-5M3 17l9 5 9-5" /></>,
  convert: <><path d="M4 7h10a3 3 0 0 1 3 3v1" /><path d="m14 8 3 3 3-3" /><path d="M20 17H10a3 3 0 0 1-3-3v-1" /><path d="m10 16-3-3-3 3" /></>,
  facesets: <><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /><circle cx="12" cy="12.5" r="2" /><path d="M8 18c.5-2 2-3 4-3s3.5 1 4 3" /></>,
  terminal: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="m7 9 3.5 3L7 15M13 15h4" /></>,
  audit: <><path d="M8 4H6a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-2" /><rect x="9" y="2.5" width="6" height="4" rx="1" /><path d="M8 11h8M8 15h8" /></>,
  settings: <><path d="M4 7h9M17 7h3M4 17h2M10 17h10" /><circle cx="15" cy="7" r="2" /><circle cx="8" cy="17" r="2" /></>,
  lite: <><path d="M20 4C10 4 5 9 5 16a3 3 0 0 0 3 3c7 0 12-5 12-15z" /><path d="M5 20l8-8" /></>,
  layout: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16M9 12h12" /></>,
  effect: <><path d="M11 3l1.8 5.2L18 10l-5.2 1.8L11 17l-1.8-5.2L4 10l5.2-1.8z" /><path d="M19 15v4M17 17h4" /></>,
  theme: <><path d="M12 3a9 9 0 1 0 0 18c1.2 0 2-.8 2-1.8 0-.5-.2-.9-.5-1.3-.3-.4-.5-.8-.5-1.3 0-1 .8-1.8 1.8-1.8H17a4 4 0 0 0 4-4C21 6.5 17 3 12 3z" /><circle cx="7.5" cy="11" r=".9" fill="currentColor" stroke="none" /><circle cx="10" cy="7" r=".9" fill="currentColor" stroke="none" /><circle cx="14.5" cy="7" r=".9" fill="currentColor" stroke="none" /></>,
  swap: <><path d="M5 8h14m-4-4 4 4-4 4" /><path d="M19 16H5m4-4-4 4 4 4" /></>,
  files: <path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />,
  queue: <path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01" />,
  results: <><rect x="3" y="4" width="18" height="16" rx="2" /><circle cx="9" cy="9.5" r="1.5" /><path d="m3 17 5-5 4 4 3-3 6 6" /></>,
};

export function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      className={className ? `ico ${className}` : "ico"}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      data-icon={name}
    >
      {PATHS[name]}
    </svg>
  );
}
