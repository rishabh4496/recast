import { useEffect, useState } from "react";
import { useStore } from "../store";
import { Button, Panel } from "../ui/ui";
import { SetEditor } from "./SetEditor";
import { Shelf } from "./Shelf";
import "./facesets.css";

/** The face sets: a shelf of all of them, and the one that is open. */
export function Facesets() {
  const facesets = useStore((s) => s.facesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const [openId, setOpenId] = useState<string | null>(() => useStore.getState().facesetToOpen);
  const [notice, setNotice] = useState<string | null>(null);
  const missing = facesets === null;
  useEffect(() => { useStore.setState({ facesetToOpen: null }); }, []); // asked for once
  useEffect(() => {
    if (missing) void loadFacesets();
  }, [missing, loadFacesets]);

  if (!facesets) {
    return (
      <Panel title="Face sets" emoji="🗂️" className="fs-panel">
        <div className="fs-loading">
          <p role="status">Loading your face sets…</p>
          <Button look="soft" emoji="🔄" onClick={() => void loadFacesets()}>Try again</Button>
        </div>
      </Panel>
    );
  }

  // Falls back to the first set when the open one is deleted.
  const shown = facesets.find((set) => set.id === openId) ?? facesets[0] ?? null;
  const open = (id: string, text?: string) => {
    setOpenId(id);
    setNotice(text ?? null);
  };
  return (
    <Panel title="Face sets" emoji="🗂️" className="fs-panel">
      <div className="fs-layout">
        <Shelf sets={facesets} openId={shown?.id ?? null} onOpen={open} />
        <SetEditor key={shown?.id ?? "none"} set={shown} notice={notice} onNotice={setNotice} onDeleted={() => { setOpenId(null); setNotice(null); }} onOpen={open} />
      </div>
    </Panel>
  );
}
