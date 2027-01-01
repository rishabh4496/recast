import { FitAddon } from "@xterm/addon-fit";
import { Terminal, type IUnicodeVersionProvider } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { useEffect, useRef } from "react";
import { useStore } from "../store";
import { useTerminal } from "./store";
import { cellWidth, hexColour, paintFrame, terminalKey } from "./text";

// Two ways to write the same fonts: changing between them makes xterm.js measure the letters again.
const FONTS = ['"JetBrains Mono Variable", Consolas, "Segoe UI Emoji", monospace', '"JetBrains Mono Variable", Consolas, "Segoe UI Emoji", ui-monospace, monospace'];
// The font comes in parts, each loaded when one of its letters is needed. These are in the dashboard from the start.
const LETTERS = "Ra─│╭█░▁✓●→·";

// xterm.js counts most emojis as one cell; the server counts them as two, like Windows Terminal does.
const widthOf = (properties: number) => (properties >> 1) & 3;
const unicode: IUnicodeVersionProvider = {
  version: "recast",
  wcwidth: cellWidth,
  charProperties(code, before) {
    let width: number = cellWidth(code), join = width === 0 && before !== 0;
    if (join) {
      const last = widthOf(before);
      if (last === 0) join = false;
      else width = code === 0xfe0f ? 2 : last; // "show the sign before me as an emoji"
    }
    return ((width & 3) << 1) | (join ? 1 : 0);
  },
};

/** The live dashboard. xterm.js is large, so this file is only loaded when somebody opens the terminal. */
export default function Screen() {
  const box = useRef<HTMLDivElement>(null), term = useRef<Terminal | null>(null), refit = useRef(() => {});
  const themeId = useStore((s) => s.themeId), textSize = useStore((s) => s.prefs.textSize);

  useEffect(() => {
    const element = box.current!;
    const view = new Terminal({
      allowProposedApi: true, // for the character widths
      disableStdin: true, scrollback: 0, cursorInactiveStyle: "none", minimumContrastRatio: 4.5,
      fontFamily: FONTS[0], fontSize: 13,
    });
    const fit = new FitAddon();
    term.current = view;
    view.loadAddon(fit);
    view.unicode.register(unicode);
    view.unicode.activeVersion = unicode.version;
    view.open(element);
    if (view.textarea) {
      view.textarea.setAttribute("aria-label", "Terminal keys: O, P, S, R, T and D");
      view.textarea.inputMode = "none"; // no keyboard over the picture on a touch screen
    }
    // Only the launcher keys do something here. Everything else stays with the browser: Tab leaves, Ctrl+C copies.
    view.attachCustomKeyEventHandler((event) => {
      const key = event.type === "keydown" ? terminalKey(event) : null;
      if (key) {
        event.preventDefault();
        event.stopPropagation(); // the editor and the stage have keys with the same letters
        void useTerminal.getState().press(key);
      }
      return false;
    });
    view.attachCustomWheelEventHandler(() => false);

    let closed = false, ready = false, planned = 0, shown = "", font = 0;
    const draw = () => {
      const frame = useTerminal.getState().frame;
      if (!frame || closed || !ready) return;
      const next = paintFrame(frame.frame, view.rows);
      if (next !== shown) view.write(shown = next);
    };
    const measure = () => {
      planned = 0;
      if (closed || !ready || !element.offsetWidth || !element.offsetHeight) return;
      const wanted = fit.proposeDimensions();
      if (!wanted || !Number.isFinite(wanted.cols) || !Number.isFinite(wanted.rows)) return;
      const cols = Math.min(400, Math.max(20, wanted.cols)), rows = Math.min(80, Math.max(5, wanted.rows));
      if (cols !== view.cols || rows !== view.rows) {
        view.resize(cols, rows);
        shown = "";
        draw();
      }
      useTerminal.getState().resize(cols, rows);
    };
    const plan = () => { planned ||= requestAnimationFrame(measure); };
    refit.current = plan;
    const watcher = new ResizeObserver(plan);
    watcher.observe(element);
    // xterm.js measures each letter once. With a font that arrives later, everything would be out of line.
    const remeasure = () => {
      view.options.fontFamily = FONTS[font = 1 - font];
      plan();
    };
    document.fonts.addEventListener("loadingdone", remeasure);
    const slow = new Promise((resolve) => setTimeout(resolve, 2000));
    void Promise.race([document.fonts.load('13px "JetBrains Mono Variable"', LETTERS).catch(() => []), slow]).then(() => {
      if (closed) return;
      ready = true;
      remeasure();
      draw();
    });
    const unsubscribe = useTerminal.subscribe((state, before) => { if (state.frame !== before.frame) draw(); });
    return () => {
      closed = true;
      cancelAnimationFrame(planned);
      watcher.disconnect();
      document.fonts.removeEventListener("loadingdone", remeasure);
      unsubscribe();
      term.current = null;
      view.dispose();
    };
  }, []);

  useEffect(() => {
    const view = term.current, element = box.current;
    if (!view || !element) return;
    const style = getComputedStyle(element), background = hexColour(style.backgroundColor) ?? "#0b0c12";
    view.options.theme = {
      background, foreground: hexColour(style.color) ?? "#e6e8f0", cursor: background, selectionBackground: "#ffffff44",
    };
  }, [themeId]);

  useEffect(() => {
    if (!term.current) return;
    term.current.options.fontSize = 13 * textSize;
    refit.current();
  }, [textSize]);

  return <div className="term-screen" ref={box} />;
}
