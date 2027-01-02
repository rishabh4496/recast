import { useEffect, useId, useMemo, useRef, useState, type ChangeEvent, type CSSProperties, type DragEvent } from "react";
import { api, facesetFileUrl } from "../api/client";
import type { Faceset, FacesetCheck, PictureCheck } from "../api/types";
import { onPhone } from "../phone/onPhone";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { CheckSummary, GradeBadge, PictureDetails } from "./Check";
import { FramePicker } from "./FramePicker";
import { addedNote, isPicture, markUsed, pictureCount, usedPictures, useFileDrop } from "./helpers";
import { isConfirmingClick } from "./confirm";
import { allTags } from "./library";

const MOVE = "application/x-recast-face-picture"; // a picture dragged inside the set
const FIRST_GOAL = 5; // clear pictures that make a good likeness
const FULL = 20; // the bar's full length

/** The set that is open: its name, its pictures and what to do with it. */
export function SetEditor({ set, notice, onNotice, onDeleted, onOpen }: {
  set: Faceset | null; notice: string | null; onNotice(text: string | null): void; onDeleted(): void;
  onOpen(id: string, notice?: string): void;
}) {
  if (!set) {
    return (
      <section className="fs-editor fs-editor-empty">
        <p className="fs-hint">Pick a face set on the shelf, or make a new one. A set holds several pictures of one person.</p>
      </section>
    );
  }
  return <Editor set={set} notice={notice} onNotice={onNotice} onDeleted={onDeleted} onOpen={onOpen} />;
}

function Editor({ set, notice, onNotice, onDeleted, onOpen }: {
  set: Faceset; notice: string | null; onNotice(text: string | null): void; onDeleted(): void;
  onOpen(id: string, notice?: string): void;
}) {
  const changeFacesets = useStore((s) => s.changeFacesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const useFaceset = useStore((s) => s.useFaceset);
  const setPage = useStore((s) => s.setPage);
  const toast = useStore((s) => s.toast);
  const sources = useStore((s) => s.sources);
  const facesets = useStore((s) => s.facesets);
  const others = useMemo(() => (facesets ?? []).filter((item) => item.id !== set.id)
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" })), [facesets, set.id]);
  const everyTag = useMemo(() => allTags(facesets ?? []), [facesets]);
  const [from, setFrom] = useState(""); // the set whose pictures are merged in
  const [asking, setAsking] = useState<string | null>(null); // "set", or the id of a picture, waiting for a second click
  const [busy, setBusy] = useState(false);
  const [picking, setPicking] = useState(false);
  const addInput = useRef<HTMLInputElement>(null);

  // The picture check: asked for by hand, then it follows the pictures of the set by itself.
  const [asked, setAsked] = useState(false);
  const [check, setCheck] = useState<FacesetCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null); // the picture whose numbers are shown, in words
  const [plan, setPlan] = useState<string[] | null>(null); // the weak pictures that will be removed, when asked to
  const running = useRef<AbortController | null>(null);

  const ids = set.pictures.map((picture) => picture.id);
  const count = ids.length;
  const membership = [...ids].sort().join();
  const source = sources.find((item) => item.faceset_id === set.id);
  const used = usedPictures(set.id);
  const changed = source !== undefined && used !== null && used.join() !== [...ids].sort().join();

  const runCheck = () => {
    running.current?.abort();
    const controller = new AbortController();
    running.current = controller;
    setChecking(true);
    setCheckError(null);
    api.checkFaceset(set.id, controller.signal)
      .then((answer) => {
        if (!controller.signal.aborted) {
          setCheck(answer);
          void loadFacesets(); // the shelf shows the score of the check
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setCheckError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (running.current === controller) {
          running.current = null;
          setChecking(false);
        }
      });
  };
  useEffect(() => {
    if (!asked) return;
    if (count === 0) {
      running.current?.abort();
      running.current = null;
      setChecking(false);
      setCheck(null);
      setCheckError(null);
      setPlan(null);
      setPicked(null);
      return;
    }
    runCheck(); // a picture was added or removed
  }, [membership, count]);
  useEffect(() => () => running.current?.abort(), []); // the set was closed: its check is dropped

  const askCheck = () => {
    if (count === 0) return;
    setAsked(true);
    runCheck();
  };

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
    if (from < 0 || to < 0 || from === to || from >= ids.length || to >= ids.length) return;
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
  const removePicture = async (id: string) => {
    setAsking(null);
    const done = await run(() => api.deleteFacesetPicture(set.id, id));
    if (done !== null) onNotice("Deleted a picture for good.");
  };
  const deleteSet = async () => {
    const done = await run(() => api.deleteFaceset(set.id));
    if (done !== null) onDeleted();
  };
  const useIt = async () => {
    setBusy(true);
    await useFaceset(set.id);
    if (useStore.getState().sources.some((item) => item.faceset_id === set.id)) markUsed(set.id, ids);
    void loadFacesets();
    setBusy(false);
  };

  const copySet = async () => {
    const made = await run(() => api.copyFaceset(set.id));
    if (made) onOpen(made.id, `Made a copy of ${set.name}. It has the same pictures, tags and note.`);
  };
  const mergeIn = async () => {
    const other = others.find((item) => item.id === from);
    if (!other) return;
    const done = await run(() => api.mergeFaceset(set.id, other.id));
    if (done) {
      setFrom("");
      const added = done.pictures.length - count;
      onNotice(added === 0 ? `${other.name} has no pictures to add. It is kept.` : `Added ${added} ${added === 1 ? "picture" : "pictures"} from ${other.name}. ${other.name} is kept.`);
    }
  };

  // Removing the weak pictures: first the list is shown and every picture can be left out, then one more click.
  const infoOf = new Map((check?.pictures ?? []).map((picture) => [picture.id, picture]));
  const weak = ids.filter((id) => infoOf.get(id)?.grade === "poor");
  const planned = (plan ?? []).filter((id) => ids.includes(id));
  const numberOf = (id: string) => ids.indexOf(id) + 1;
  const removePlanned = async () => {
    const gone = planned;
    setPlan(null);
    setPicked(null);
    if (!gone.length) return;
    const done = await run(async () => {
      try {
        for (const id of gone) await api.deleteFacesetPicture(set.id, id);
      } finally {
        await loadFacesets();
      }
      return true;
    });
    if (done !== null) onNotice(`Removed ${gone.length} weak ${gone.length === 1 ? "picture" : "pictures"}.`);
  };

  const live = count === 0 ? "Start with 5 clear pictures."
    : count < FIRST_GOAL ? `${FIRST_GOAL - count} more to reach 5 clear pictures.`
      : count < FULL ? "Good start. Different angles and light make it better."
        : "Plenty. Extra pictures add little.";

  const pickedInfo = picked ? infoOf.get(picked) : undefined;
  const pickedId = picked !== null && ids.includes(picked) ? picked : null;

  const [nameDraft, setNameDraft] = useState(set.name);
  const nameFocused = useRef(false);
  const nameCancelled = useRef(false);
  useEffect(() => {
    if (!nameFocused.current) setNameDraft(set.name);
  }, [set.name]);

  return (
    <section className="fs-editor" aria-label="Open face set" data-over={drop.over} {...drop.zone}>
      <input className="fs-name" aria-label="Set name" value={nameDraft} maxLength={60}
        onFocus={() => { nameFocused.current = true; nameCancelled.current = false; }}
        onChange={(event) => setNameDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") {
            nameCancelled.current = true;
            setNameDraft(set.name);
            event.currentTarget.blur();
          }
        }}
        onBlur={(event) => {
          nameFocused.current = false;
          if (nameCancelled.current) {
            nameCancelled.current = false;
            setNameDraft(set.name);
            return;
          }
          const text = event.currentTarget.value.trim();
          if (text) {
            setNameDraft(text);
            rename(text);
          } else setNameDraft(set.name);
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
        <Button look="soft" emoji={set.favourite ? "⭐" : "☆"} aria-pressed={set.favourite} disabled={busy}
          onClick={() => void run(() => api.changeFaceset(set.id, { favourite: !set.favourite }))}>
          {set.favourite ? "Favourite" : "Make favourite"}
        </Button>
        <Button look="soft" emoji="📌" aria-pressed={set.in_cast} disabled={busy || count === 0}
          title="A face that is kept in the cast is in the studio every time Recast starts"
          onClick={() => void run(() => api.changeFaceset(set.id, { in_cast: !set.in_cast }))}>
          {set.in_cast ? "Kept in the cast" : "Keep in the cast"}
        </Button>
        {!onPhone() && (
          <>
            <Button look="soft" emoji="📂" onClick={() => void api.openFacesetFolder(set.id).catch((error: unknown) => toast(error instanceof Error ? error.message : String(error), "error"))}>Show folder</Button>
            <p className="fs-hint fs-folder">Saved in {set.folder}</p>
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
        <Button look="soft" emoji="🩺" disabled={checking || count === 0} onClick={askCheck}>Check pictures</Button>
        <Button look="soft" emoji="📑" disabled={busy || count === 0} onClick={() => void copySet()}>Copy this set</Button>
        <a className="btn btn-soft" href={facesetFileUrl(set.id)} download>
          <span className="btn-emoji" aria-hidden>📦</span><span>Export .fsz</span>
        </a>
        {asking === "set" ? (
          <>
            <Button className="fs-danger" emoji="🗑️" disabled={busy} onClick={(event) => { if (isConfirmingClick(event.detail)) void deleteSet(); }}>Delete for good</Button>
            <Button look="soft" emoji="↩️" disabled={busy} onClick={() => setAsking(null)}>Keep</Button>
          </>
        ) : (
          <Button look="ghost" emoji="🗑️" disabled={busy} onClick={() => setAsking("set")}>Delete set</Button>
        )}
      </div>

      {notice && <p className="fs-note" role="status">{notice}</p>}

      {asked && (
        <section className="fs-check" aria-label="Picture check" aria-busy={checking}>
          <header className="fs-check-head">
            <h3><span aria-hidden>🩺</span> Picture check</h3>
            {checking && <span className="fs-hint" role="status">Checking pictures…</span>}
          </header>
          {checkError && (
            <div className="fs-check-error">
              <p className="fs-picker-note-error" role="alert">{checkError}</p>
              <Button look="soft" emoji="🔄" disabled={checking} onClick={runCheck}>Try again</Button>
            </div>
          )}
          {check && <CheckSummary check={check} />}
          {check && plan === null && weak.length > 0 && (
            <Button look="soft" emoji="🧹" disabled={busy || checking} onClick={() => { setPlan(weak); setPicked(null); }}>
              Remove the {weak.length} weak {weak.length === 1 ? "picture" : "pictures"}
            </Button>
          )}
          {plan !== null && (
            <div className="fs-plan" role="group" aria-label="Pictures to remove">
              <p className="fs-status-text">
                {planned.length === 0
                  ? "No pictures will be removed."
                  : `These ${planned.length === 1 ? "picture" : `${planned.length} pictures`} will be removed. They are marked in the grid. Keep any you like.`}
              </p>
              <div className="fs-actions">
                <Button className="fs-danger" emoji="🗑️" disabled={busy || planned.length === 0} onClick={() => void removePlanned()}>
                  Delete {planned.length === 1 ? "it" : `${planned.length} pictures`} for good
                </Button>
                <Button look="soft" emoji="↩️" onClick={() => setPlan(null)}>Keep them all</Button>
              </div>
            </div>
          )}
          {pickedId !== null && pickedInfo && (
            <PictureDetails picture={pickedInfo} number={numberOf(pickedId)}
              copyOf={pickedInfo.duplicate_of !== null && ids.includes(pickedInfo.duplicate_of) ? numberOf(pickedInfo.duplicate_of) : null} />
          )}
        </section>
      )}

      {count > 0 ? (
        <ul className="fs-grid">
          {set.pictures.map((picture, index) => (
            <Tile key={picture.id} id={picture.id} url={picture.url} index={index} count={count} busy={busy} asking={asking === picture.id}
              info={infoOf.get(picture.id)} planned={planned.includes(picture.id)} planning={plan !== null}
              picked={picked === picture.id}
              onPick={() => setPicked(picked === picture.id ? null : picture.id)}
              onLeaveOut={() => setPlan((list) => (list ?? []).filter((item) => item !== picture.id))}
              onPutBack={() => setPlan((list) => [...(list ?? []), picture.id])}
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

      <div className="fs-extra">
        <TagsEditor tags={set.tags} all={everyTag} disabled={busy} onSave={async (tags) => (await run(() => api.changeFaceset(set.id, { tags }))) !== null} />
        <NoteEditor note={set.note} disabled={busy} onSave={(note) => void run(() => api.changeFaceset(set.id, { note }))} />
        {others.length > 0 && (
          <form className="fs-merge" onSubmit={(event) => { event.preventDefault(); void mergeIn(); }}>
            <label>
              <span>Add the pictures of</span>
              <select value={from} disabled={busy} onChange={(event) => setFrom(event.target.value)}>
                <option value="">Choose a face set</option>
                {others.map((item) => <option key={item.id} value={item.id}>{item.name} · {pictureCount(item.pictures.length)}</option>)}
              </select>
            </label>
            <Button type="submit" look="soft" emoji="🔗" disabled={busy || !from}>Merge in</Button>
            <p className="fs-hint">The other set stays as it is.</p>
          </form>
        )}
      </div>

      {picking && <FramePicker setId={set.id} onClose={() => setPicking(false)} />}
    </section>
  );
}

type TileProps = {
  id: string; url: string; index: number; count: number; busy: boolean; asking: boolean;
  info: PictureCheck | undefined; planned: boolean; planning: boolean; picked: boolean;
  onPick(): void; onLeaveOut(): void; onPutBack(): void;
  onMove(to: number): void; onCover(): void; onAsk(): void; onRemove(): void; onKeep(): void; onDropHere(pictureId: string): void;
};

/** One picture of the set. Drag it onto another to move it, or use the buttons. */
function Tile({ id, url, index, count, busy, asking, info, planned, planning, picked, onPick, onLeaveOut, onPutBack,
  onMove, onCover, onAsk, onRemove, onKeep, onDropHere }: TileProps) {
  const [over, setOver] = useState(false);
  const isMine = (event: DragEvent) => event.dataTransfer.types.includes(MOVE);
  return (
    <li className="fs-tile" data-cover={index === 0} data-over={over} data-planned={planned} data-picked={picked} draggable={!busy}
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
      {info && <GradeBadge picture={info} />}
      {planned && <span className="fs-tile-will">🧹 Will be removed</span>}
      <div className="fs-tile-tools">
        <Button look="ghost" className="fs-tile-btn" emoji="⬅️" disabled={busy || index === 0} onClick={() => onMove(index - 1)}>Earlier</Button>
        <Button look="ghost" className="fs-tile-btn" emoji="➡️" disabled={busy || index === count - 1} onClick={() => onMove(index + 1)}>Later</Button>
        <Button look="ghost" className="fs-tile-btn" emoji="🖼️" disabled={busy || index === 0} onClick={onCover}>Make cover</Button>
      </div>
      {info && (
        <div className="fs-tile-tools">
          <Button look="ghost" className="fs-tile-btn" emoji="🔍" aria-pressed={picked} aria-label={`${picked ? "Hide" : "Show"} the numbers of picture ${index + 1}`}
            onClick={onPick}>{picked ? "Hide" : "Details"}</Button>
          {planning && info.grade === "poor" && (planned
            ? <Button look="soft" className="fs-tile-btn" emoji="↩️" disabled={busy} onClick={onLeaveOut}>Keep it</Button>
            : <Button look="soft" className="fs-tile-btn" emoji="🧹" disabled={busy} onClick={onPutBack}>Remove it</Button>)}
        </div>
      )}
      {asking ? (
        <div className="fs-tile-tools">
          <Button className="fs-danger fs-tile-btn" emoji="🗑️" disabled={busy} onClick={(event) => { if (isConfirmingClick(event.detail)) onRemove(); }}>Delete for good</Button>
          <Button look="soft" className="fs-tile-btn" onClick={onKeep}>Keep</Button>
        </div>
      ) : (
        <Button look="ghost" className="fs-tile-btn" emoji="🗑️" disabled={busy} onClick={onAsk}>Remove</Button>
      )}
    </li>
  );
}

const TAG_LIMIT = 12;

/** The tags of a set: removed with a cross, added in a box that suggests the tags of other sets. */
function TagsEditor({ tags, all, disabled, onSave }: { tags: string[]; all: string[]; disabled: boolean; onSave(tags: string[]): Promise<boolean> }) {
  const listId = useId();
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const add = async () => {
    if (disabled) return;
    const value = text.trim().replace(/\s+/g, " ");
    if (!value) return;
    if (tags.some((tag) => tag.toLowerCase() === value.toLowerCase())) return setProblem("This set has that tag already.");
    if (tags.length >= TAG_LIMIT) return setProblem(`A set can have up to ${TAG_LIMIT} tags.`);
    setProblem(null);
    if (await onSave([...tags, value])) {
      setText((current) => (current.trim().replace(/\s+/g, " ") === value ? "" : current));
    }
  };
  return (
    <section className="fs-meta-block" aria-label="Tags">
      <h3 className="fs-meta-title">Tags <span className="fs-hint">{tags.length} of {TAG_LIMIT}</span></h3>
      {tags.length > 0 && (
        <ul className="fs-tag-list">
          {tags.map((tag) => (
            <li key={tag} className="fs-tag">
              <span>{tag}</span>
              <button type="button" className="fs-tag-x" disabled={disabled} aria-label={`Remove the tag ${tag}`}
                onClick={() => void onSave(tags.filter((item) => item !== tag))}>×</button>
            </li>
          ))}
        </ul>
      )}
      <form className="fs-tag-add" onSubmit={(event) => { event.preventDefault(); void add(); }}>
        <input className="fs-input" list={listId} value={text} maxLength={24} aria-label="Add a tag" placeholder="Add a tag, for example Family"
          onChange={(event) => setText(event.target.value)} />
        <datalist id={listId}>
          {all.filter((tag) => !tags.some((item) => item.toLowerCase() === tag.toLowerCase())).map((tag) => <option key={tag} value={tag} />)}
        </datalist>
        <Button type="submit" look="soft" emoji="🏷️" disabled={disabled || !text.trim()}>Add tag</Button>
      </form>
      {problem && <p className="fs-picker-note-error" role="alert">{problem}</p>}
    </section>
  );
}

/** A note for the set. Saved when the box is left, up to 500 characters. */
function NoteEditor({ note, disabled, onSave }: { note: string; disabled: boolean; onSave(note: string): void }) {
  const id = useId();
  const [text, setText] = useState(note);
  const focused = useRef(false);
  useEffect(() => {
    if (!focused.current) setText(note);
  }, [note]);
  return (
    <section className="fs-meta-block" aria-label="Note">
      <label htmlFor={id} className="fs-meta-title">Note</label>
      <textarea id={id} className="fs-input fs-note-box" rows={2} maxLength={500} value={text} disabled={disabled}
        placeholder="Anything to remember about this set"
        onFocus={() => { focused.current = true; }}
        onChange={(event) => setText(event.target.value)}
        onBlur={() => {
          focused.current = false;
          const next = text.trim();
          setText(next);
          if (next !== note) onSave(next);
        }} />
      <span className="fs-hint">{text.length} of 500 characters</span>
    </section>
  );
}
