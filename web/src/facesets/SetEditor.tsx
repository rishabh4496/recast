import { useRef, useState, type ChangeEvent, type CSSProperties, type DragEvent } from "react";
import { api, facesetFileUrl } from "../api/client";
import type { Faceset } from "../api/types";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { FramePicker } from "./FramePicker";
import { addedNote, isPicture, markUsed, pictureCount, usedPictures, useFileDrop } from "./helpers";

const MOVE = "application/x-recast-face-picture"; // a picture dragged inside the set
const FIRST_GOAL = 5; // clear pictures that make a good likeness
const FULL = 20; // the bar's full length

/** The set that is open: its name, its pictures and what to do with it. */
export function SetEditor({ set, notice, onNotice, onDeleted }: {
  set: Faceset | null; notice: string | null; onNotice(text: string | null): void; onDeleted(): void;
}) {
  if (!set) {
    return (
      <section className="fs-editor fs-editor-empty">
        <p className="fs-hint">Pick a face set on the shelf, or make a new one. A set holds several pictures of one person.</p>
      </section>
    );
  }
  return <Editor set={set} notice={notice} onNotice={onNotice} onDeleted={onDeleted} />;
}

function Editor({ set, notice, onNotice, onDeleted }: {
  set: Faceset; notice: string | null; onNotice(text: string | null): void; onDeleted(): void;
}) {
  const changeFacesets = useStore((s) => s.changeFacesets);
  const useFaceset = useStore((s) => s.useFaceset);
  const setPage = useStore((s) => s.setPage);
  const toast = useStore((s) => s.toast);
  const sources = useStore((s) => s.sources);
  const [asking, setAsking] = useState<string | null>(null); // "set", or the id of a picture, waiting for a second click
  const [busy, setBusy] = useState(false);
  const [picking, setPicking] = useState(false);
  const addInput = useRef<HTMLInputElement>(null);

  const ids = set.pictures.map((picture) => picture.id);
  const count = ids.length;
  const source = sources.find((item) => item.faceset_id === set.id);
  const used = usedPictures(set.id);
  const changed = source !== undefined && used !== null && used.join() !== [...ids].sort().join();

  const run = async <T,>(change: () => Promise<T>) => {
    setBusy(true);
    const answer = await changeFacesets(change);
    setBusy(false);
    return answer;
  };
  const rename = (text: string) => {
    if (text !== set.name) void run(() => api.changeFaceset(set.id, { name: text }));
  };
  const reorder = (from: number, to: number) => {
    if (from === to) return;
    const order = [...ids];
    order.splice(to, 0, ...order.splice(from, 1));
    void run(() => api.changeFaceset(set.id, { pictures: order }));
  };
  const addPictures = async (files: File[]) => {
    const pictures = files.filter(isPicture);
    if (pictures.length < files.length) toast("Only pictures can be added to a face set 🖼️");
    if (!pictures.length) return;
    const answer = await run(() => api.addFacesetPictures(set.id, pictures));
    if (answer) onNotice(addedNote(answer));
  };
  const drop = useFileDrop((files) => void addPictures(files));
  const removePicture = (id: string) => {
    setAsking(null);
    void run(() => api.deleteFacesetPicture(set.id, id));
  };
  const deleteSet = async () => {
    const done = await run(() => api.deleteFaceset(set.id));
    if (done !== null) onDeleted();
  };
  const useIt = async () => {
    setBusy(true);
    await useFaceset(set.id);
    if (useStore.getState().sources.some((item) => item.faceset_id === set.id)) markUsed(set.id, ids);
    setBusy(false);
  };

  const live = count === 0 ? "Start with 5 clear pictures."
    : count < FIRST_GOAL ? `${FIRST_GOAL - count} more to reach 5 clear pictures.`
      : count < FULL ? "Good start. Different angles and light make it better."
        : "Plenty. Extra pictures add little.";

  return (
    <section className="fs-editor" aria-label="Open face set" data-over={drop.over} {...drop.zone}>
      <input className="fs-name" aria-label="Set name" defaultValue={set.name} maxLength={60}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") {
            event.currentTarget.value = set.name;
            event.currentTarget.blur();
          }
        }}
        onBlur={(event) => {
          const text = event.currentTarget.value.trim();
          if (text) rename(text);
          else event.currentTarget.value = set.name;
        }} />

      <div className="fs-status">
        {source && !changed && (
          <>
            <span className="fs-pill">In the studio</span>
            <Button look="solid" emoji="🎬" onClick={() => setPage("studio")}>Go to the studio</Button>
          </>
        )}
        {source && changed && (
          <>
            <p className="fs-status-text">The pictures changed after this set was added. Add it again to use them.</p>
            <Button look="solid" emoji="🔁" disabled={busy || count === 0} onClick={() => void useIt()}>Add it again</Button>
            <Button look="soft" emoji="🎬" onClick={() => setPage("studio")}>Go to the studio</Button>
          </>
        )}
        {!source && (
          <>
            <Button look="solid" emoji="🎭" disabled={busy || count === 0} onClick={() => void useIt()}>Use in the studio</Button>
            {count === 0 && <p className="fs-hint">Add a few pictures first.</p>}
          </>
        )}
      </div>

      <div className="fs-coach">
        <div className="fs-track" role="progressbar" aria-label="Pictures in this set" aria-valuemin={0} aria-valuemax={FULL}
          aria-valuenow={Math.min(count, FULL)} aria-valuetext={pictureCount(count)}>
          <span className="fs-track-fill" style={{ "--fill": Math.min(count / FULL, 1) } as CSSProperties} />
          <span className="fs-track-mark" aria-hidden />
        </div>
        <p className="fs-coach-text" role="status">{pictureCount(count)}. {live}</p>
        <p className="fs-hint">Best with 5 to 20 clear pictures of one person: different angles and light, and no other people.</p>
      </div>

      <div className="fs-actions">
        <Button look="soft" emoji="➕" disabled={busy} onClick={() => addInput.current?.click()}>Add pictures</Button>
        <input ref={addInput} type="file" accept="image/*" multiple hidden
          onChange={(event: ChangeEvent<HTMLInputElement>) => {
            void addPictures(Array.from(event.target.files ?? []));
            event.target.value = "";
          }} />
        <Button look="soft" emoji="🎬" disabled={busy} onClick={() => setPicking(true)}>Add a face from the studio</Button>
        <a className="btn btn-soft" href={facesetFileUrl(set.id)} download>
          <span className="btn-emoji" aria-hidden>📦</span><span>Export .fsz</span>
        </a>
        {asking === "set" ? (
          <>
            <Button className="fs-danger" emoji="🗑️" disabled={busy} onClick={() => void deleteSet()}>Delete for good</Button>
            <Button look="soft" emoji="↩️" onClick={() => setAsking(null)}>Keep</Button>
          </>
        ) : (
          <Button look="ghost" emoji="🗑️" onClick={() => setAsking("set")}>Delete set</Button>
        )}
      </div>

      {notice && <p className="fs-note" role="status">{notice}</p>}

      {count > 0 ? (
        <ul className="fs-grid">
          {set.pictures.map((picture, index) => (
            <Tile key={picture.id} id={picture.id} url={picture.url} index={index} count={count} busy={busy} asking={asking === picture.id}
              onMove={(to) => reorder(index, to)}
              onCover={() => reorder(index, 0)}
              onAsk={() => setAsking(picture.id)}
              onRemove={() => removePicture(picture.id)}
              onKeep={() => setAsking(null)}
              onDropHere={(id) => reorder(ids.indexOf(id), index)} />
          ))}
        </ul>
      ) : (
        <p className="fs-empty">No pictures yet. Drop photos of one person here, or use the buttons above.</p>
      )}

      {picking && <FramePicker setId={set.id} onClose={() => setPicking(false)} />}
    </section>
  );
}

type TileProps = {
  id: string; url: string; index: number; count: number; busy: boolean; asking: boolean;
  onMove(to: number): void; onCover(): void; onAsk(): void; onRemove(): void; onKeep(): void; onDropHere(pictureId: string): void;
};

/** One picture of the set. Drag it onto another to move it, or use the buttons. */
function Tile({ id, url, index, count, busy, asking, onMove, onCover, onAsk, onRemove, onKeep, onDropHere }: TileProps) {
  const [over, setOver] = useState(false);
  const isMine = (event: DragEvent) => event.dataTransfer.types.includes(MOVE);
  return (
    <li className="fs-tile" data-cover={index === 0} data-over={over} draggable={!busy}
      onDragStart={(event) => {
        event.dataTransfer.setData(MOVE, id);
        event.dataTransfer.effectAllowed = "move";
      }}
      onDragOver={(event) => {
        if (!isMine(event)) return;
        event.preventDefault();
        setOver(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false);
      }}
      onDrop={(event) => {
        if (!isMine(event)) return;
        event.preventDefault();
        setOver(false);
        onDropHere(event.dataTransfer.getData(MOVE));
      }}>
      <img src={`${url}?width=240`} alt={`Picture ${index + 1}`} draggable={false} />
      {index === 0 && <span className="fs-tile-badge">Cover</span>}
      <div className="fs-tile-tools">
        <Button look="ghost" className="fs-tile-btn" emoji="⬅️" disabled={busy || index === 0} onClick={() => onMove(index - 1)}>Earlier</Button>
        <Button look="ghost" className="fs-tile-btn" emoji="➡️" disabled={busy || index === count - 1} onClick={() => onMove(index + 1)}>Later</Button>
        <Button look="ghost" className="fs-tile-btn" emoji="🖼️" disabled={busy || index === 0} onClick={onCover}>Make cover</Button>
      </div>
      {asking ? (
        <div className="fs-tile-tools">
          <Button className="fs-danger fs-tile-btn" emoji="🗑️" disabled={busy} onClick={onRemove}>Delete for good</Button>
          <Button look="soft" className="fs-tile-btn" onClick={onKeep}>Keep</Button>
        </div>
      ) : (
        <Button look="ghost" className="fs-tile-btn" emoji="🗑️" disabled={busy} onClick={onAsk}>Remove</Button>
      )}
    </li>
  );
}
