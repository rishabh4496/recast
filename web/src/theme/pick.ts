import { flushSync } from "react-dom";
import { useStore } from "../store";
import type { ThemeId } from "./themes";

/** Change the theme; the new one spreads out from the middle of `from`. */
export function pickTheme(id: ThemeId, from?: Element) {
  const apply = () => flushSync(() => useStore.getState().setTheme(id));
  if (useStore.getState().calm || !document.startViewTransition || !from) return apply();
  const box = from.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
  const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
  document.startViewTransition(apply).ready.then(() => {
    document.documentElement.animate(
      { clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
      { duration: 650, easing: "cubic-bezier(0.3, 0, 0.2, 1)", pseudoElement: "::view-transition-new(root)" },
    );
  }).catch(() => {});
}
