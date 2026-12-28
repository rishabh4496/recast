/** Sizes of the panels around the stage, in pixels at normal text size. */
export type LayoutSizes = {
  left: number; right: number; // widths
  film: number; // height of the filmstrip
  jobs: number; // height of the panel under the settings
  leftOpen: boolean; rightOpen: boolean; timelineOpen: boolean;
};
export const LAYOUT: LayoutSizes = { left: 268, right: 344, film: 56, jobs: 0, leftOpen: true, rightOpen: true, timelineOpen: true };
// jobs: 0 means as high as its content
export const LIMITS = { left: [200, 520], right: [270, 640], film: [40, 240], jobs: [96, 520] } as const;
/** Below this the panels are stacked and the page scrolls. */
export const STACKED = 1000;
const STAGE = 380; // the stage never gets narrower than this

export const LAYOUT_PRESETS: { id: string; name: string; emoji: string; hint: string; sizes: LayoutSizes }[] = [
  { id: "balanced", name: "Balanced", emoji: "⚖️", hint: "A bit of everything", sizes: LAYOUT },
  { id: "focus", name: "Big preview", emoji: "🖼️", hint: "Only the picture and the timeline", sizes: { ...LAYOUT, leftOpen: false, rightOpen: false } },
  { id: "editor", name: "Editor", emoji: "🎞️", hint: "A tall filmstrip for trimming", sizes: { ...LAYOUT, film: 130, left: 230 } },
  { id: "tuning", name: "Fine tuning", emoji: "🎛️", hint: "Wide settings", sizes: { ...LAYOUT, right: 470, left: 230 } },
];

/** Width that both side panels together may take. */
export const roomForPanels = (width: number, scale: number) => width / scale - STAGE - 60;
const clamp = (value: number, [low, high]: readonly [number, number]) => Math.round(Math.min(high, Math.max(low, value)));

/** What fits in this window: the panels give way before the stage does. */
export function fitLayout(sizes: LayoutSizes, scale = 1, width = innerWidth, height = innerHeight): LayoutSizes {
  let left = clamp(sizes.left, LIMITS.left), right = clamp(sizes.right, LIMITS.right);
  if (width > STACKED) {
    const room = roomForPanels(width, scale), used = (sizes.leftOpen ? left : 0) + (sizes.rightOpen ? right : 0);
    if (used > room) {
      const share = room / used;
      left = clamp(left * share, LIMITS.left);
      right = clamp(right * share, LIMITS.right);
    }
  }
  const tall = height / scale;
  return {
    ...sizes, left, right,
    film: clamp(sizes.film, [LIMITS.film[0], Math.max(LIMITS.film[0], Math.min(LIMITS.film[1], tall * 0.3))]),
    jobs: sizes.jobs && clamp(sizes.jobs, [LIMITS.jobs[0], Math.max(LIMITS.jobs[0], Math.min(LIMITS.jobs[1], tall * 0.55))]),
  };
}
