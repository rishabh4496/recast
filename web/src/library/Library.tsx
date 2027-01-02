import { motion } from "motion/react";
import { useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent, type KeyboardEvent, type PointerEvent } from "react";
import { isMediaFile, MEDIA_TYPES } from "../batch/ClipBoard";
import { api, captureAnglesProgressText, captureFailureText, FACESET_ANGLE_LIMIT_SECONDS, FACESET_ANGLE_MAX_FRAMES, frameUrl, isAbortError } from "../api/client";
import type { Faceset, Source, SwapOptions, TargetFace } from "../api/types";
import { useEditor } from "../editor/store";
import { setNameFrom } from "../facesets/name";
import { useHdrStore } from "../hdr/store";
import { isPainted } from "../paint/strokes";
import { useStore, useTarget } from "../store";
import { Button, IconButton, Panel } from "../ui/ui";
import "./library.css";

const MODES: { value: SwapOptions["mode"]; emoji: string; label: string; hint: string }[] = [
  { value: "all", emoji: "🌍", label: "Everyone", hint: "Everyone in the frame gets the chosen face." },
  { value: "first", emoji: "👈", label: "First face", hint: "Only the leftmost face in each frame changes." },
  { value: "in_order", emoji: "🔢", label: "In order", hint: "The first face gets card 1, the next gets card 2, and so on." },
  { value: "selected", emoji: "🎯", label: "Pick each", hint: "You choose who gets which face." },
];
const MOVE = "application/x-recast-source"; // drag of a face card inside the hand
const NO_PEOPLE: TargetFace[] = [];

const isFaceFile = (file: File) => file.type.startsWith("image/") || file.name.toLowerCase().endsWith(".fsz");
const isFileDrag = (event: DragEvent) => event.dataTransfer.types.includes("Files");

function clock(seconds: number) {
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function personLabel(index: number, face: TargetFace, width: number) {
  const x = (face.box[0] + face.box[2]) / 2 / width;
  const side = x < 1 / 3 ? "left" : x > 2 / 3 ? "right" : "middle";
  return `Person ${index + 1} · ${side}`;
}

/** A drop zone for image or video files. `over` is true while a file hovers it. */
function useFileDrop(onFiles: (files: File[]) => void) {
  const [over, setOver] = useState(false);
  return {
    over,
    zone: {
      onDragOver(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        setOver(true);
      },
      onDragLeave(event: DragEvent) {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false);
      },
      onDrop(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        setOver(false);
        onFiles(Array.from(event.dataTransfer.files));
      },
    },
  };
}

export function Library() {
  const mode = useStore((s) => s.options?.mode);
  const targetId = useStore((s) => s.targetId);
  const [waiting, setWaiting] = useState<string | null>(null); // person waiting for a face card
  useEffect(() => { setWaiting(null); }, [targetId]);
  return (
    <Panel title="Cast" emoji="🎭" className="lib">
      <div className="lib-scroll">
        <Hand waiting={mode === "selected" ? waiting : null} onPicked={() => setWaiting(null)} />
        <SavedFaces />
        <Modes />
        {mode === "selected" && <People waiting={waiting} onWait={setWaiting} />}
        <Media />
      </div>
    </Panel>
  );
}

function Hand({ waiting, onPicked }: { waiting: string | null; onPicked(): void }) {
  const sources = useStore((s) => s.sources);
  const sourceId = useStore((s) => s.sourceId);
  const mode = useStore((s) => s.options?.mode);
  const assignments = useStore((s) => s.assignments);
  const adding = useStore((s) => s.uploading === "sources");
  const addSources = useStore((s) => s.addSources);
  const moveSource = useStore((s) => s.moveSource);
  const removeSource = useStore((s) => s.removeSource);
  const selectSource = useStore((s) => s.selectSource);
  const assign = useStore((s) => s.assign);
  const toast = useStore((s) => s.toast);
  const setPage = useStore((s) => s.setPage);
  const facesets = useStore((s) => s.facesets);
  const keepSource = useStore((s) => s.keepSource);
  const saved = useMemo(() => new Set((facesets ?? []).filter((set) => set.in_cast).map((set) => set.id)), [facesets]);
  const [over, setOver] = useState<string | null>(null); // card a dragged card is over
  const addFaces = (files: File[]) => {
    const faces = files.filter(isFaceFile);
    if (faces.length < files.length) toast("Only pictures and .fsz face sets can be added 🖼️");
    void addSources(faces);
  };
  const drop = useFileDrop(addFaces);
  const linked = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const source of Object.values(assignments)) counts[source] = (counts[source] ?? 0) + 1;
    return counts;
  }, [assignments]);
  const pick = (id: string) => {
    if (!waiting) return selectSource(id);
    assign(waiting, id);
    onPicked();
  };
  const numbered = mode === "in_order";

  return (
    <section className="lib-section" aria-labelledby="lib-faces">
      <div className="lib-head">
        <div>
          <h3 id="lib-faces"><span aria-hidden>🙂</span> Who appears</h3>
          <p className="lib-hint">{numbered ? "Order matters now. Card 1 goes to the first face." : "The lit card is the face in use."}</p>
        </div>
        <IconButton emoji="🗂️" text="Sets" label="Open your saved face sets" onClick={() => setPage("facesets")} />
        <FileButton label="Add faces" accept="image/*,.fsz" busy={adding} onFiles={addFaces} />
      </div>
      <div className="lib-drop" data-over={drop.over} {...drop.zone}>
        {sources.length > 0 ? (
          <ul className="lib-hand" data-waiting={waiting !== null}>
            {sources.map((source, index) => (
              <FaceCard key={source.id} source={source} index={index} count={sources.length} numbered={numbered}
                selected={source.id === sourceId} links={linked[source.id] ?? 0} showLinks={mode === "selected"}
                over={over === source.id}
                kept={source.faceset_id !== null && saved.has(source.faceset_id)}
                onKeep={() => void keepSource(source.id)}
                onPick={() => pick(source.id)}
                onMove={(to) => void moveSource(source.id, to)}
                onRemove={() => void removeSource(source.id)}
                onTarget={(active) => setOver(active ? source.id : null)}
                onDropHere={(dragged) => {
                  setOver(null);
                  if (dragged && dragged !== source.id) void moveSource(dragged, index);
                }} />
            ))}
          </ul>
        ) : (
          !adding && <p className="lib-empty">No faces yet. Add a clear photo of a face, or drop one here.</p>
        )}
        {adding && <Progress label="Adding faces…" />}
      </div>
    </section>
  );
}

type FaceCardProps = {
  source: Source; index: number; count: number; selected: boolean; numbered: boolean;
  links: number; showLinks: boolean; over: boolean; kept: boolean;
  onKeep(): void; onPick(): void; onMove(to: number): void; onRemove(): void;
  onTarget(active: boolean): void; onDropHere(draggedId: string): void;
};

function FaceCard({ source, index, count, selected, numbered, links, showLinks, over, kept, onKeep, onPick, onMove, onRemove, onTarget, onDropHere }: FaceCardProps) {
  const [confirmRemoval, setConfirmRemoval] = useState(false);
  const notes = [
    source.pictures > 1 && `🗂️ ${source.pictures} pictures`,
    showLinks && links > 0 && `🔗 ${links} ${links === 1 ? "person" : "people"}`,
  ].filter(Boolean).join(" · ");

  // The card turns towards the pointer and its light follows it. Plain style variables, no re-render.
  const tiltTo = (event: PointerEvent<HTMLLIElement>) => {
    if (useStore.getState().calm) return;
    const box = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height;
    const style = event.currentTarget.style;
    style.setProperty("--rx", `${(0.5 - y) * 22}deg`);
    style.setProperty("--ry", `${(x - 0.5) * 22}deg`);
    style.setProperty("--gx", `${x * 100}%`);
    style.setProperty("--gy", `${y * 100}%`);
  };
  const untilt = (event: PointerEvent<HTMLLIElement>) => {
    event.currentTarget.style.setProperty("--rx", "0deg");
    event.currentTarget.style.setProperty("--ry", "0deg");
  };

  return (
    <li className="lib-card" data-selected={selected} data-over={over} draggable
      onDragStart={(event) => {
        event.dataTransfer.setData(MOVE, source.id);
        event.dataTransfer.setData("text/plain", source.name);
        event.dataTransfer.effectAllowed = "move";
      }}
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes(MOVE)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        onTarget(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) onTarget(false);
      }}
      onDrop={(event) => {
        if (!event.dataTransfer.types.includes(MOVE)) return;
        event.preventDefault();
        onDropHere(event.dataTransfer.getData(MOVE));
      }}
      onDragEnd={() => onTarget(false)}
      onPointerMove={tiltTo}
      onPointerLeave={untilt}
      onKeyDown={(event) => {
        if (!event.altKey) return;
        const step = event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : 0;
        if (!step || index + step < 0 || index + step >= count) return;
        event.preventDefault();
        onMove(index + step);
      }}>
      {numbered && <span className="lib-num">{index + 1}</span>}
      <button type="button" className="lib-card-pick" aria-pressed={selected} onClick={onPick}>
        <img className={source.pictures > 1 ? "lib-face lib-stack" : "lib-face"} src={source.thumb} alt="" draggable={false} />
        <span className="lib-card-name">{source.name}</span>
      </button>
      {notes && <span className="lib-card-meta">{notes}</span>}
      {confirmRemoval ? (
        <span className="lib-card-remove-confirm" role="group" aria-label={`Remove ${source.name}?`}>
          <span>{kept ? "Take off the cast for now? It is back at the next start." : "Remove this face?"}</span>
          <Button look="ghost" onClick={() => { setConfirmRemoval(false); onRemove(); }}>Remove</Button>
          <Button look="ghost" onClick={() => setConfirmRemoval(false)}>Cancel</Button>
        </span>
      ) : (
        <>
          <div className="lib-card-tools">
            <IconButton className="lib-tool" emoji="⬅️" text="Back" label={`Move ${source.name} earlier`} disabled={index === 0} onClick={() => onMove(index - 1)} />
            <IconButton className="lib-tool" emoji="➡️" text="Next" label={`Move ${source.name} later`} disabled={index === count - 1} onClick={() => onMove(index + 1)} />
            <IconButton className="lib-tool" emoji="🗑️" text="Drop" label={`Remove ${source.name}`} onClick={() => setConfirmRemoval(true)} />
          </div>
          <Button look="ghost" emoji={kept ? "✅" : "💾"} className="lib-keep" disabled={kept} onClick={onKeep}
            title={kept ? "Saved: in the cast every time Recast starts" : "Save this face, so that it is here every time Recast starts"}>
            {kept ? "Saved" : "Save"}
          </Button>
        </>
      )}
    </li>
  );
}

/** The face sets on this computer. The pinned ones are in the cast at every start. */
function SavedFaces() {
  const facesets = useStore((s) => s.facesets);
  const sources = useStore((s) => s.sources);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const changeFacesets = useStore((s) => s.changeFacesets);
  const useFaceset = useStore((s) => s.useFaceset);
  const editFaceset = useStore((s) => s.editFaceset);
  const removeSource = useStore((s) => s.removeSource);
  const toast = useStore((s) => s.toast);
  const [asking, setAsking] = useState<string | null>(null);
  const missing = facesets === null;
  useEffect(() => {
    if (missing) void loadFacesets();
  }, [missing, loadFacesets]);
  const ordered = useMemo(() => [...(facesets ?? [])].sort((a, b) =>
    Number(b.in_cast) - Number(a.in_cast) || a.name.localeCompare(b.name, undefined, { sensitivity: "base" })), [facesets]);
  const remove = async (set: Faceset) => {
    setAsking(null);
    const shown = sources.filter((source) => source.faceset_id === set.id);
    if (await changeFacesets(() => api.deleteFaceset(set.id)) === null) return;
    for (const source of shown) if (useStore.getState().sources.some((item) => item.id === source.id)) await removeSource(source.id);
  };
  const showFolder = (set: Faceset) => {
    void api.openFacesetFolder(set.id)
      .then(() => toast(`Opened ${set.folder}`, "info"))
      .catch((error: unknown) => toast(error instanceof Error ? error.message : String(error), "error"));
  };

  return (
    <section className="lib-section" aria-labelledby="lib-saved">
      <div>
        <h3 id="lib-saved"><span aria-hidden>📌</span> Face library</h3>
        <p className="lib-hint">Saved on this computer. Pinned faces are in the cast every time Recast starts.</p>
      </div>
      {ordered.length === 0 ? (
        <p className="lib-empty">Nothing saved yet. Press Save on a face card.</p>
      ) : (
        <ul className="lib-library">
          {ordered.map((set) => {
            const inStudio = sources.some((source) => source.faceset_id === set.id);
            return (
              <li key={set.id} className="lib-saved" data-active={set.in_cast}>
                <button type="button" className="lib-row-pick" disabled={inStudio || !set.pictures.length}
                  title={inStudio ? "Already in the cast" : `Add ${set.name} to the cast`} onClick={() => void useFaceset(set.id)}>
                  {set.pictures[0] ? <img src={set.pictures[0].url} alt="" /> : <img alt="" />}
                  <span className="lib-row-text">
                    <strong title={set.name}>{set.name}</strong>
                    <small>{set.pictures.length} {set.pictures.length === 1 ? "picture" : "pictures"}{inStudio ? " · in the cast" : ""}</small>
                  </span>
                </button>
                {asking === set.id ? (
                  <span className="lib-remove-confirm" role="group" aria-label={`Delete ${set.name}?`}>
                    <span>Delete {set.name} and its pictures from this computer?</span>
                    <Button look="ghost" onClick={() => void remove(set)}>Delete for good</Button>
                    <Button look="ghost" onClick={() => setAsking(null)}>Cancel</Button>
                  </span>
                ) : (
                  <div className="lib-saved-tools">
                    <IconButton className="lib-tool" emoji="📌" text={set.in_cast ? "Pinned" : "Pin"} pressed={set.in_cast}
                      label={set.in_cast ? `Do not put ${set.name} into the cast at start` : `Put ${set.name} into the cast at every start`}
                      disabled={!set.pictures.length} onClick={() => void changeFacesets(() => api.changeFaceset(set.id, { in_cast: !set.in_cast }))} />
                    <IconButton className="lib-tool" emoji="✏️" text="Edit" label={`Edit ${set.name}`} onClick={() => editFaceset(set.id)} />
                    <IconButton className="lib-tool" emoji="📂" text="Folder" label={`Show the folder of ${set.name}`} onClick={() => showFolder(set)} />
                    <IconButton className="lib-tool" emoji="🗑️" text="Delete" label={`Delete ${set.name}`} onClick={() => setAsking(set.id)} />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function Modes() {
  const mode = useStore((s) => s.options?.mode);
  const loaded = useStore((s) => s.options !== null);
  const setOption = useStore((s) => s.setOption);
  const onKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step = event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + MODES.length) % MODES.length;
    setOption("mode", MODES[next].value);
    (event.currentTarget.parentElement?.children[next] as HTMLElement).focus();
  };
  return (
    <section className="lib-section" aria-labelledby="lib-modes">
      <h3 id="lib-modes"><span aria-hidden>🧭</span> Who gets a new face</h3>
      <div className="lib-modes" role="radiogroup" aria-labelledby="lib-modes">
        {MODES.map((item, index) => (
          <button key={item.value} type="button" role="radio" className="lib-mode" title={item.hint} disabled={!loaded}
            aria-checked={mode === item.value} tabIndex={(mode ?? MODES[0].value) === item.value ? 0 : -1}
            onClick={() => setOption("mode", item.value)} onKeyDown={(event) => onKey(event, index)}>
            <span className="lib-mode-emoji" aria-hidden>{item.emoji}</span>
            <strong>{item.label}</strong>
          </button>
        ))}
      </div>
      <p className="lib-hint">{MODES.find((item) => item.value === mode)?.hint}</p>
    </section>
  );
}

function People({ waiting, onWait }: { waiting: string | null; onWait(id: string | null): void }) {
  const targetId = useStore((s) => s.targetId);
  const frame = useStore((s) => s.frame);
  const people = useStore((s) => (s.targetId ? s.people[s.targetId] : undefined) ?? NO_PEOPLE);
  const searched = useStore((s) => s.targetId !== null && s.targetId in s.peopleFrame);
  const peopleFrame = useStore((s) => (s.targetId ? s.peopleFrame[s.targetId] : undefined));
  const sources = useStore((s) => s.sources);
  const assignments = useStore((s) => s.assignments);
  const facesets = useStore((s) => s.facesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const finding = useStore((s) => s.findingFaces);
  const findFaces = useStore((s) => s.findFaces);
  const assign = useStore((s) => s.assign);
  const target = useTarget();
  const width = target?.width ?? 1;
  const [captureFace, setCaptureFace] = useState<string | null>(null);
  const [captureName, setCaptureName] = useState("");
  const [destinationId, setDestinationId] = useState("");
  const [capturing, setCapturing] = useState(false);
  const [captureNote, setCaptureNote] = useState<{ text: string; error?: boolean } | null>(null);
  /** The angle scan that is running, if any. Closing its panel or leaving this view stops it. */
  const scan = useRef<AbortController | null>(null);
  // Leaving the view or switching to another clip stops a scan that is still running for the old one.
  useEffect(() => () => scan.current?.abort(), [targetId]);
  const currentFrame = targetId !== null && peopleFrame === frame;

  const openCapture = (face: TargetFace, label: string) => {
    if (captureFace === face.id) {
      scan.current?.abort();
      setCaptureFace(null);
      setCaptureNote(null);
      return;
    }
    setCaptureFace(face.id);
    setCaptureName(setNameFrom(`${target?.name ?? "Video"} · ${label}`));
    setDestinationId("");
    setCaptureNote(null);
    if (facesets === null) void loadFacesets();
  };

  const cancelScan = () => scan.current?.abort();

  const runCapture = async (face: TargetFace, createNew: boolean) => {
    if (!targetId || target?.kind !== "video" || capturing || !currentFrame) return;
    const controller = new AbortController();
    scan.current = controller;
    setCapturing(true);
    setCaptureNote({ text: `Scanning up to ${FACESET_ANGLE_MAX_FRAMES} spaced frames for this person…` });
    let createdSetId: string | null = null;
    try {
      let setId = destinationId;
      let setName = facesets?.find((item) => item.id === setId)?.name ?? "";
      if (createNew) {
        const name = captureName.trim();
        if (!name) throw new Error("Enter a name for the new face set.");
        const created = await api.addFaceset(name);
        setId = created.id;
        createdSetId = created.id;
        setName = created.name;
      }
      if (!setId) throw new Error("Choose a face set first.");
      const answer = await api.captureFacesetAngles(setId, targetId, face.id, (job) => {
        if (scan.current === controller) setCaptureNote({ text: captureAnglesProgressText(job) });
      }, controller.signal);
      // Cancelled or left just as the answer came in: no refresh and no note about the set.
      if (controller.signal.aborted || scan.current !== controller) return;
      await loadFacesets();
      if (controller.signal.aborted || scan.current !== controller) return;
      const views = answer.views.length ? answer.views.join(", ") : "none";
      const missing = answer.missing.length ? ` Missing: ${answer.missing.join(", ")}.` : " All five view groups were found.";
      const limit = answer.timed_out ? ` Scan reached the ${FACESET_ANGLE_LIMIT_SECONDS}-second limit.` : "";
      setCaptureNote({ text: `Scanned ${answer.scanned} frames and added ${answer.added} views (${views}) to ${setName}.${missing}${limit}` });
    } catch (error) {
      const cancelled = isAbortError(error) || controller.signal.aborted;
      if (createdSetId) {
        try { await api.deleteFaceset(createdSetId); } catch { /* Keep the original capture error visible. */ }
      }
      if (!cancelled || createdSetId) await loadFacesets();
      if (scan.current === controller) {
        setCaptureNote(cancelled ? { text: "Scan cancelled." } : { text: captureFailureText(error), error: true });
      }
    } finally {
      if (scan.current === controller) {
        scan.current = null;
        setCapturing(false);
      }
    }
  };

  return (
    <section className="lib-section" aria-labelledby="lib-pick">
      <h3 id="lib-pick"><span aria-hidden>🎯</span> Who gets which face</h3>
      <Button look="solid" emoji={finding ? "⏳" : "🔍"} disabled={!targetId || finding} onClick={() => void findFaces()}>
        {finding ? "Looking…" : "Find faces in this frame"}
      </Button>
      {people.length === 0 ? (
        <p className="lib-hint">{searched ? "Nobody found in this frame. Move to another frame and try again." : "Find faces to see who is in this frame."}</p>
      ) : (
        <>
          {targetId && <FrameNote targetId={targetId} />}
          <ol className="lib-links">
            {people.map((face, index) => {
              const source = sources.find((item) => item.id === assignments[face.id]);
              const label = personLabel(index, face, width);
              return (
                <li key={face.id} className="lib-link" data-linked={Boolean(source)}>
                  <button type="button" className="lib-person" aria-pressed={waiting === face.id}
                    onClick={() => onWait(waiting === face.id ? null : face.id)}>
                    <img src={face.thumb} alt="" />
                    <span>{label}</span>
                  </button>
                  <span className="lib-arrow" aria-hidden>➜</span>
                  {source ? (
                    <motion.span key={source.id} className="lib-new" initial={{ scale: 0.4, opacity: 0 }}
                      animate={{ scale: 1, opacity: 1 }} transition={{ type: "spring", stiffness: 480, damping: 20 }}>
                      <img src={source.thumb} alt="" />
                      <span>{source.name}</span>
                    </motion.span>
                  ) : (
                    <span className="lib-new lib-new-empty">Nobody yet</span>
                  )}
                  <select className="lib-select" aria-label={`Who gets the face of ${label}`} value={source?.id ?? ""}
                    onChange={(event) => assign(face.id, event.target.value || null)}>
                    <option value="">Nobody</option>
                    {sources.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                  </select>
                  {target?.kind === "video" && (
                    <div className="lib-angle-wrap">
                      <Button look="ghost" emoji="📐" disabled={!currentFrame || capturing}
                        title={currentFrame ? "Capture clear views of this person across the video" : "Find faces again in the current frame first"}
                        aria-expanded={captureFace === face.id} onClick={() => openCapture(face, label)}>
                        {captureFace === face.id ? "Close angle capture" : "Capture face angles"}
                      </Button>
                      {captureFace === face.id && (
                        <div className="lib-angle-panel">
                          <p>Scan up to {FACESET_ANGLE_MAX_FRAMES} spaced frames for the clearest views of this person. It can only save angles that appear in the video and stops after {FACESET_ANGLE_LIMIT_SECONDS} seconds.</p>
                          <label className="lib-angle-field">New face set name
                            <input value={captureName} maxLength={60} onChange={(event) => setCaptureName(event.target.value)} />
                          </label>
                          <Button look="solid" emoji={capturing ? "⏳" : "✨"} disabled={capturing || !captureName.trim()}
                            onClick={() => void runCapture(face, true)}>
                            {capturing ? "Capturing…" : "Create set and capture"}
                          </Button>
                          {facesets?.length ? (
                            <>
                              <label className="lib-angle-field">Or add to a saved set
                                <select value={destinationId} onChange={(event) => setDestinationId(event.target.value)}>
                                  <option value="">Choose a face set</option>
                                  {facesets.map((item: Faceset) => <option key={item.id} value={item.id}>{item.name}</option>)}
                                </select>
                              </label>
                              <Button disabled={capturing || !destinationId}
                                onClick={() => void runCapture(face, false)}>
                                {capturing ? "Capturing…" : "Capture into selected set"}
                              </Button>
                            </>
                          ) : facesets !== null ? <p className="lib-angle-empty">No saved sets yet. Create a new set to capture these angles.</p> :
                            <p className="lib-angle-empty">Loading saved face sets…</p>}
                          {capturing && <Button look="soft" emoji="⏹️" onClick={cancelScan}>Cancel scan</Button>}
                          {captureNote && <p className={`lib-angle-note${captureNote.error ? " is-error" : ""}`} role="status">{captureNote.text}</p>}
                        </div>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          <p className="lib-hint">{waiting ? "Now click a face card above." : "Click a person, then a face card. Or use the menu."}</p>
        </>
      )}
    </section>
  );
}

/** Only this small part follows the frame, which changes while the video plays. */
function FrameNote({ targetId }: { targetId: string }) {
  const moved = useStore((s) => s.peopleFrame[targetId] !== s.frame);
  return moved ? <p className="lib-hint">You moved to another frame. Find faces again to update the list.</p> : null;
}

function Media() {
  const targets = useStore((s) => s.targets);
  const targetId = useStore((s) => s.targetId);
  const setups = useStore((s) => s.setups);
  const paint = useStore((s) => s.paint);
  const adding = useStore((s) => s.uploading === "targets");
  const addTargets = useStore((s) => s.addTargets);
  const selectTarget = useStore((s) => s.selectTarget);
  const removeTarget = useStore((s) => s.removeTarget);
  const [confirmRemoval, setConfirmRemoval] = useState<string | null>(null);
  const toast = useStore((s) => s.toast);
  const conversions = useHdrStore((s) => s.conversions);
  const addMedia = (files: File[]) => {
    const media = files.filter(isMediaFile);
    if (media.length < files.length) toast("Only photos and videos can be added 🎞️");
    void addTargets(media);
  };
  const drop = useFileDrop(addMedia);
  return (
    <section className="lib-section" aria-labelledby="lib-where">
      <div className="lib-head">
        <div>
          <h3 id="lib-where"><span aria-hidden>🎬</span> Where</h3>
          <p className="lib-hint">The photos and videos to change.</p>
        </div>
        <FileButton label="Add media" accept={MEDIA_TYPES} busy={adding} onFiles={addMedia} />
      </div>
      <div className="lib-drop" data-over={drop.over} {...drop.zone}>
        {targets.length > 0 ? (
          <ul className="lib-media">
            {targets.map((target) => (
              <li key={target.id} className="lib-row" data-active={target.id === targetId}>
                <button type="button" className="lib-row-pick" aria-current={target.id === targetId ? "true" : undefined}
                  onClick={() => selectTarget(target.id)}>
                  <img src={frameUrl(target.id, 0, 200)} alt="" />
                  <span className="lib-row-text">
                    <strong title={target.name}>{target.name}</strong>
                    <small>{target.kind === "video" ? `🎞️ Video · ${clock(target.duration)}` : "🖼️ Photo"}</small>
                    {target.hdr && <small className="lib-hdr" title="Recorded in HDR. Recast works with a copy in normal colours." aria-label="HDR. Recorded in HDR. Recast works with a copy in normal colours.">HDR</small>}
                    {setups[target.id] && <small className="lib-own">🎛️ Own settings</small>}
                    {isPainted(paint[target.id]) && <small className="lib-painted">🖌️ Painted</small>}
                  </span>
                </button>
                <div className="lib-row-tools">
                  <IconButton className="lib-tool" emoji="✂️" text="Edit" label={`Edit ${target.name}`}
                    onClick={() => useEditor.getState().open(target.id)} />
                  {confirmRemoval !== target.id && (
                    <IconButton className="lib-tool" emoji="🗑️" text="Remove" label={`Remove ${target.name}`}
                      onClick={() => setConfirmRemoval(target.id)} />
                  )}
                </div>
                {confirmRemoval === target.id && (
                  <span className="lib-remove-confirm" role="group" aria-label={`Remove ${target.name}?`}>
                    <span>Delete this clip and its saved settings?</span>
                    <Button look="ghost" onClick={() => { setConfirmRemoval(null); void removeTarget(target.id); }}>Delete for good</Button>
                    <Button look="ghost" onClick={() => setConfirmRemoval(null)}>Keep</Button>
                  </span>
                )}
              </li>
            ))}
          </ul>
        ) : (
          !adding && <p className="lib-empty">Nothing to change yet. Add a photo or video, or drop one here.</p>
        )}
        {adding && <Progress label="Adding media…" />}
        {Object.values(conversions).map((item) => (
          <p className={`lib-progress${item.status === "unavailable" ? " lib-progress-note" : ""}`} role="status" key={item.id}>
            {item.status === "unavailable" ? item.message : item.status === "done" ? `Normal-colour copy ready for ${item.name}.` : `Turning the HDR colours of ${item.name} into normal ones… ${Math.round(item.progress * 100)}%`}
          </p>
        ))}
      </div>
    </section>
  );
}

function FileButton({ label, accept, busy, onFiles }: {
  label: string; accept: string; busy: boolean; onFiles(files: File[]): void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <Button look="soft" emoji="➕" disabled={busy} aria-label={label} title={label} onClick={() => input.current?.click()}>Add</Button>
      <input ref={input} type="file" accept={accept} multiple hidden
        onChange={(event: ChangeEvent<HTMLInputElement>) => {
          onFiles(Array.from(event.target.files ?? []));
          event.target.value = "";
        }} />
    </>
  );
}

function Progress({ label }: { label: string }) {
  return <p className="lib-progress" role="status">{label}</p>;
}
