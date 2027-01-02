import { useEffect } from "react";
import { useStore } from "../store";
import { Bin } from "./Bin";
import { EditStage } from "./EditStage";
import { useEditor } from "./store";
import { Strip } from "./Strip";
import { Tools } from "./Tools";
import "./editor.css";

export function Editor() {
  useKeys();
  useEffect(() => () => { useEditor.getState().hold(false); useEditor.setState({ playing: false, cropping: false }); }, []);
  // A visit with nothing in the editor starts with the file of the Studio.
  useEffect(() => {
    const { clips, past, add } = useEditor.getState(), { targetId } = useStore.getState();
    if (!clips.length && !past.length && targetId) add([targetId]);
  }, []);
  return (
    <div className="edit">
      <Bin />
      <EditStage />
      <Tools />
      <Strip />
    </div>
  );
}

function useKeys() {
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      const at = event.target instanceof Element ? event.target : null, editor = useEditor.getState(), key = event.key.toLowerCase();
      if (event.defaultPrevented || at?.closest("input:not([type=range]):not([type=checkbox]), textarea, select, [contenteditable]")) return;
      if (document.querySelector('[role="dialog"], dialog[open], [aria-modal="true"]')) return;
      const run = (action: () => void) => { event.preventDefault(); action(); };
      if (event.ctrlKey || event.metaKey) {
        if (key === "z") run(event.shiftKey ? editor.redo : editor.undo);
        else if (key === "y") run(editor.redo);
        return;
      }
      if (event.altKey) return;
      const once = (action: () => void) => run(() => { if (!event.repeat) action(); }); // not again and again while the key is down
      const second = Math.round(useStore.getState().targets.find((t) => t.id === editor.clips.find((c) => c.key === editor.selected)?.target_id)?.fps ?? 0) || 1;
      if (key === "escape" && editor.cropping) run(() => editor.setCropping(false));
      else if (key === " " && !at?.closest("button, input, a, [role=slider]")) once(() => editor.setPlaying(!editor.playing));
      else if ((key === "arrowleft" || key === "arrowright") && !at?.closest("input, [role=slider], [role=radiogroup], [data-keys]"))
        run(() => editor.step((key === "arrowleft" ? -1 : 1) * (event.shiftKey ? second : 1)));
      else if (key === "s") once(editor.split);
      else if (key === "c") once(() => editor.setCropping(!editor.cropping));
      else if ((key === "delete" || key === "backspace") && editor.selected && !at?.closest("input, textarea, select, button:not(.strip-part-btn), a, [role=slider], [data-keys]")) once(() => editor.remove(editor.selected!));
    };
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, []);
}
