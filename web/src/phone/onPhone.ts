const CHOICE = "recast.view"; // "phone" or "desktop", when somebody has chosen

/** Whether to show the phone page: on a narrow touch screen, on the page a QR code leads to, or when chosen. */
export function onPhone() {
  if (location.pathname === "/pair") return true;
  const asked = new URLSearchParams(location.search).get("view");
  try {
    if (asked === "phone" || asked === "desktop") localStorage.setItem(CHOICE, asked);
    const chosen = localStorage.getItem(CHOICE);
    if (chosen) return chosen === "phone";
  } catch { /* storage is off */ }
  return matchMedia("(pointer: coarse) and (max-width: 820px), (pointer: coarse) and (max-height: 500px)").matches;
}

/** Change between the two pages and load again. */
export function showView(view: "phone" | "desktop") {
  try { localStorage.setItem(CHOICE, view); } catch { /* the address below still does it */ }
  location.assign(`/?view=${view}`);
}
