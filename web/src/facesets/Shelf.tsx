import { useMemo, useRef, useState, type ChangeEvent, type CSSProperties, type FormEvent, type PointerEvent } from "react";
import { api } from "../api/client";
import type { Faceset, Source } from "../api/types";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { addedNote, ago, isFaceset, isPicture, pictureCount, useFileDrop } from "./helpers";

const SEARCH_FROM = 8; // with more sets than this, a search box shows

/** The shelf: every face set as a photo pile, with ways to make, import and find them. */
export function Shelf({ sets, openId, onOpen }: {
  sets: Faceset[]; openId: string | null; onOpen(id: string, notice?: string): void;
}) {
  const changeFacesets = useStore((s) => s.changeFacesets);
  const toast = useStore((s) => s.toast);
  const sources = useStore((s) => s.sources);
  const [name, setName] = useState("");
  const [query, setQuery] = useState("");
  const [fromStudio, setFromStudio] = useState(false);
  const [busy, setBusy] = useState(false);
  const importInput = useRef<HTMLInputElement>(null);
  const inStudio = useMemo(() => new Set(sources.map((source) => source.faceset_id)), [sources]);
  const choices = useMemo(() => sources.filter((source) => !source.faceset_id), [sources]);
  const shown = useMemo(() => {
    const words = query.trim().toLowerCase();
    return words ? sets.filter((set) => set.name.toLowerCase().includes(words)) : sets;
  }, [sets, query]);

  const run = async <T,>(change: () => Promise<T>) => {
    setBusy(true);
    const answer = await changeFacesets(change);
    setBusy(false);
    return answer;
  };
  const create = async (event: FormEvent) => {
    event.preventDefault();
    const text = name.trim();
    if (!text) return;
    const made = await run(() => api.addFaceset(text));
    if (made) {
      setName("");
      onOpen(made.id);
    }
  };
  const fromSource = async (source: Source) => {
    const made = await run(() => api.addFaceset(source.name, source.id));
    if (made) onOpen(made.id, `Made from ${source.name}. Add pictures from other angles to improve it.`);
  };
  const importFiles = async (files: File[]) => {
    const made = await run(() => api.importFacesets(files));
    if (made?.length) onOpen(made[0].id, `Imported ${made.length === 1 ? made[0].name : `${made.length} face sets`}.`);
  };
  /** Dropped pictures make a new set at once, named after the first file. */
  const fromPictures = async (files: File[]) => {
    const answer = await run(async () => {
      const made = await api.addFaceset(files[0].name.replace(/\.[^.]+$/, "").slice(0, 60) || "New face set");
      return { made, result: await api.addFacesetPictures(made.id, files) };
    });
    if (answer) onOpen(answer.made.id, addedNote(answer.result));
  };
  const drop = useFileDrop((files) => {
    const faces = files.filter(isFaceset), pictures = files.filter(isPicture);
    if (faces.length + pictures.length < files.length) toast("Only pictures and .fsz face sets can be added 🖼️");
    if (faces.length) void importFiles(faces);
    if (pictures.length) void fromPictures(pictures);
  });

  return (
    <section className="fs-shelf" aria-label="All face sets" data-over={drop.over} {...drop.zone}>
      <form className="fs-make" onSubmit={create}>
        <input className="fs-input" value={name} placeholder="For example: Anna" aria-label="Name for a new face set"
          onChange={(event) => setName(event.target.value)} />
        <Button type="submit" look="solid" emoji="➕" disabled={!name.trim() || busy}>Create</Button>
      </form>
      <div className="fs-row">
        <Button look="soft" emoji="📥" disabled={busy} onClick={() => importInput.current?.click()}>Import .fsz</Button>
        <input ref={importInput} type="file" accept=".fsz" multiple hidden
          onChange={(event: ChangeEvent<HTMLInputElement>) => {
            void importFiles(Array.from(event.target.files ?? []));
            event.target.value = "";
          }} />
        <Button look="soft" emoji="🎭" aria-expanded={fromStudio} disabled={busy} onClick={() => setFromStudio(!fromStudio)}>
          From a face in the studio
        </Button>
      </div>
      {fromStudio && (choices.length > 0 ? (
        <ul className="fs-from">
          {choices.map((source) => (
            <li key={source.id}>
              <button type="button" className="fs-from-pick" disabled={busy} onClick={() => void fromSource(source)}>
                <img src={source.thumb} alt="" />
                <span>{source.name}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : <p className="fs-hint">No other faces in the studio. Add one there first.</p>)}

      {sets.length > SEARCH_FROM && (
        <input type="search" className="fs-input" aria-label="Search face sets" placeholder="Search by name" value={query}
          onChange={(event) => setQuery(event.target.value)} />
      )}
      {sets.length === 0 ? (
        <p className="fs-empty">No face sets yet. Name one above, import a .fsz file, or drop pictures of one person here.</p>
      ) : shown.length === 0 ? (
        <p className="fs-empty">No set is called “{query.trim()}”.</p>
      ) : (
        <ul className="fs-shelf-grid">
          {shown.map((set) => (
            <li key={set.id}>
              <SetCard set={set} open={set.id === openId} inStudio={inStudio.has(set.id)} onOpen={() => onOpen(set.id)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** A set as a pile of photos: the cover in front, up to three more fanned out behind it. */
function SetCard({ set, open, inStudio, onOpen }: { set: Faceset; open: boolean; inStudio: boolean; onOpen(): void }) {
  const cover = set.pictures[0];
  // The card turns towards the pointer. Plain style variables, no re-render.
  const tiltTo = (event: PointerEvent<HTMLButtonElement>) => {
    if (useStore.getState().calm) return;
    const box = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height;
    event.currentTarget.style.setProperty("--rx", `${(0.5 - y) * 16}deg`);
    event.currentTarget.style.setProperty("--ry", `${(x - 0.5) * 16}deg`);
  };
  const untilt = (event: PointerEvent<HTMLButtonElement>) => {
    event.currentTarget.style.setProperty("--rx", "0deg");
    event.currentTarget.style.setProperty("--ry", "0deg");
  };
  return (
    <button type="button" className="fs-set" aria-current={open ? "true" : undefined} onClick={onOpen}
      onPointerMove={tiltTo} onPointerLeave={untilt}>
      <span className="fs-pile" aria-hidden>
        {set.pictures.slice(1, 4).map((picture, index) => (
          <img key={picture.id} className="fs-pile-back" src={`${picture.url}?width=160`} alt=""
            style={{ "--i": index + 1 } as CSSProperties} />
        ))}
        {cover ? <img className="fs-pile-cover" src={`${cover.url}?width=240`} alt="" /> : <span className="fs-pile-empty" />}
      </span>
      <span className="fs-set-text">
        <strong>{set.name}</strong>
        <small>{pictureCount(set.pictures.length)} · Changed {ago(set.updated)}</small>
      </span>
      {inStudio && <span className="fs-pill">In the studio</span>}
    </button>
  );
}
