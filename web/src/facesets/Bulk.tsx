import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api } from "../api/client";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { saveBlob } from "./library";

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** What to do with the sets that are selected. Every change asks the server once, for all of them. */
export function Bulk({ ids, tags, onClear, onAll, onNotice }: {
  ids: string[]; tags: string[]; onClear(): void; onAll(): void; onNotice(text: string): void;
}) {
  const changeFacesets = useStore((s) => s.changeFacesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const toast = useStore((s) => s.toast);
  const listId = useId();
  const [tag, setTag] = useState("");
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState<{ done: number; total: number } | null>(null);
  const stop = useRef<AbortController | null>(null);
  useEffect(() => () => stop.current?.abort(), []); // leaving the selection stops the checks

  const count = plural(ids.length, "face set");
  const change = async (what: Parameters<typeof api.manyFacesets>[1], text?: string) => {
    setBusy(true);
    const answer = await changeFacesets(() => api.manyFacesets(ids, what, text));
    setBusy(false);
    return answer;
  };
  const tagChange = async (what: "tag" | "untag") => {
    const text = tag.trim().replace(/\s+/g, " ");
    if (!text) return;
    const done = await change(what, text);
    if (done) {
      setTag("");
      onNotice(what === "tag" ? `Added the tag “${text}” to ${count}.` : `Removed the tag “${text}” from ${count}.`);
    }
  };
  const addTag = (event: FormEvent) => {
    event.preventDefault();
    void tagChange("tag");
  };
  const exportZip = async () => {
    setBusy(true);
    try {
      saveBlob(await api.exportFacesets(ids), "Face sets.zip");
      onNotice(`Saved a zip with ${count}.`);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  };
  const checkAll = async () => {
    const controller = new AbortController();
    stop.current = controller;
    let done = 0, failed = 0;
    setChecking({ done, total: ids.length });
    for (const id of ids) {
      if (controller.signal.aborted) break;
      try {
        await api.checkFaceset(id, controller.signal);
      } catch {
        if (controller.signal.aborted) break;
        failed += 1;
      }
      done += 1;
      setChecking({ done, total: ids.length });
    }
    stop.current = null;
    setChecking(null);
    await loadFacesets();
    const note = failed ? ` ${plural(failed, "set")} could not be checked.` : "";
    onNotice(`${controller.signal.aborted ? "Stopped after" : "Checked"} ${plural(done, "set")} of ${ids.length}.${note}`);
  };
  const remove = async () => {
    setAsking(false);
    const done = await change("delete");
    if (done) {
      onClear();
      onNotice(`Deleted ${count} for good.`);
    }
  };

  return (
    <section className="fs-bulk" aria-label="Selected face sets">
      <div className="fs-bulk-head">
        <strong role="status">{count} selected</strong>
        <Button look="ghost" emoji="✔️" onClick={onAll}>Select all shown</Button>
        <Button look="ghost" emoji="✖️" onClick={onClear}>Clear</Button>
      </div>
      <div className="fs-actions">
        <Button look="soft" emoji="⭐" disabled={busy} onClick={() => void change("favourite")}>Favourite</Button>
        <Button look="soft" emoji="☆" disabled={busy} onClick={() => void change("unfavourite")}>Not a favourite</Button>
        <Button look="soft" emoji="📦" disabled={busy} onClick={() => void exportZip()}>Export as zip</Button>
        {checking ? (
          <>
            <span className="fs-hint" role="status">Checking {Math.min(checking.done + 1, checking.total)} of {checking.total}…</span>
            <Button look="soft" emoji="⏹️" onClick={() => stop.current?.abort()}>Stop</Button>
          </>
        ) : (
          <Button look="soft" emoji="🩺" disabled={busy} onClick={() => void checkAll()}>Check quality</Button>
        )}
      </div>
      <form className="fs-bulk-tag" onSubmit={addTag}>
        <input className="fs-input" value={tag} list={listId} maxLength={24} aria-label="Tag for the selected sets" placeholder="A tag, for example Family"
          onChange={(event) => setTag(event.target.value)} />
        <datalist id={listId}>{tags.map((item) => <option key={item} value={item} />)}</datalist>
        <Button type="submit" look="soft" emoji="🏷️" disabled={busy || !tag.trim()}>Add tag</Button>
        <Button look="ghost" emoji="🧽" disabled={busy || !tag.trim()} onClick={() => void tagChange("untag")}>Remove tag</Button>
      </form>
      <div className="fs-actions">
        {asking ? (
          <>
            <Button className="fs-danger" emoji="🗑️" disabled={busy} onClick={() => void remove()}>Delete {count} for good</Button>
            <Button look="soft" emoji="↩️" onClick={() => setAsking(false)}>Keep them</Button>
          </>
        ) : (
          <Button look="ghost" emoji="🗑️" disabled={busy} onClick={() => setAsking(true)}>Delete…</Button>
        )}
      </div>
    </section>
  );
}
