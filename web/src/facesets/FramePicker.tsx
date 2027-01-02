import { useEffect, useId, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { api, ApiError, captureAnglesProgressText, captureFailureText, FACESET_ANGLE_LIMIT_SECONDS, FACESET_ANGLE_MAX_FRAMES, frameUrl, isAbortError } from "../api/client";
import type { Target, TargetFace } from "../api/types";
import { useStore } from "../store";
import { formatTime } from "../timeline/view";
import { Button, Slider } from "../ui/ui";

const MOVED = "You moved to another frame. Find faces again.";
const BUSY = "The engine is busy with a swap. Try again when it has finished.";

const count = (pictures: number) => `${pictures} ${pictures === 1 ? "picture" : "pictures"}`;

function frameText(value: number, target: Target) {
  const place = `${value + 1} of ${target.frames}`;
  return target.fps > 0 ? `${place} · ${formatTime(value, target.fps)}` : place;
}

/** Where a face box sits on the picture, in percent. */
function boxStyle(face: TargetFace, target: Target): CSSProperties {
  const [x1, y1, x2, y2] = face.box;
  return {
    left: `${(x1 / target.width) * 100}%`, top: `${(y1 / target.height) * 100}%`,
    width: `${((x2 - x1) / target.width) * 100}%`, height: `${((y2 - y1) / target.height) * 100}%`,
  };
}

export function FramePicker({ setId, onClose }: { setId: string; onClose(): void }) {
  const titleId = useId(), selectId = useId(), dialog = useRef<HTMLDialogElement>(null);
  /** The angle scan that is running, if any. Closing the picker or leaving the page stops it. */
  const scan = useRef<AbortController | null>(null);
  const addingRef = useRef(false);
  const findTicket = useRef(0);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
    return () => {
      mounted.current = false;
      findTicket.current++;
      scan.current?.abort();
    };
  }, []);
  const targets = useStore((s) => s.targets);
  const faceset = useStore((s) => s.facesets?.find((item) => item.id === setId));
  const changeFacesets = useStore((s) => s.changeFacesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  // The studio's clip and frame are only the start: changing them here never changes the studio.
  const [clipId, setClipId] = useState(() => {
    const state = useStore.getState();
    return state.targetId ?? state.targets[0]?.id ?? null;
  });
  const [frame, setFrame] = useState(() => useStore.getState().frame);
  const [shown, setShown] = useState({ clipId, frame });
  const [loaded, setLoaded] = useState("");
  const [failed, setFailed] = useState("");
  const [found, setFound] = useState<{ where: string; faces: TargetFace[] } | null>(null);
  const [finding, setFinding] = useState(false);
  const [adding, setAdding] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [note, setNote] = useState<{ text: string; error?: boolean } | null>(null);

  const target = targets.find((item) => item.id === clipId) ?? null;
  const last = Math.max(0, (target?.frames ?? 1) - 1);
  const where = `${clipId}:${frame}`;
  // Faces only count for the frame they were found in.
  const faces = found?.where === where ? found.faces : null;
  const picture = shown.clipId ? frameUrl(shown.clipId, shown.frame, 960) : null;
  const ready = picture !== null && loaded === picture;
  const frameFailed = picture !== null && failed === picture;

  // The picture follows the frame once the slider has been still for a moment.
  useEffect(() => {
    const timer = window.setTimeout(() => setShown({ clipId, frame }), 120);
    return () => window.clearTimeout(timer);
  }, [clipId, frame]);

  const moveTo = (value: number) => {
    if (scanning) return;
    const next = Math.min(last, Math.max(0, value));
    if (next === frame) return;
    findTicket.current++;
    setFinding(false);
    setFrame(next);
    if (faces) {
      setFound(null);
      setNote({ text: MOVED });
    } else setNote(null);
  };

  const pickClip = (id: string) => {
    if (scanning) return;
    findTicket.current++;
    setFinding(false);
    setClipId(id);
    setFrame(0);
    if (faces) {
      setFound(null);
      setNote({ text: "You changed clip. Find faces again." });
    } else setNote(null);
  };

  const findFaces = async () => {
    if (!target || finding) return;
    const ticket = ++findTicket.current;
    const targetWhere = where;
    setFinding(true);
    setNote(null);
    try {
      const result = await api.findFaces(target.id, frame);
      if (!mounted.current || ticket !== findTicket.current) return;
      setFound({ where: targetWhere, faces: result });
    } catch (error) {
      if (!mounted.current || ticket !== findTicket.current) return;
      const busy = error instanceof ApiError && error.status === 409;
      setNote({ text: busy ? BUSY : error instanceof Error ? error.message : String(error), error: true });
    } finally {
      if (mounted.current && ticket === findTicket.current) setFinding(false);
    }
  };

  const addFace = async (face: TargetFace, number: number) => {
    if (!target || addingRef.current) return;
    addingRef.current = true;
    setAdding(true);
    try {
      const changed = await changeFacesets(() => api.addFacesetFace(setId, target.id, face.id));
      if (!mounted.current) return;
      setNote(changed
        ? { text: `Added face ${number} to ${changed.name}. The set has ${count(changed.pictures.length)} now.` }
        : { text: "That face could not be added. Try again.", error: true });
    } finally {
      addingRef.current = false;
      if (mounted.current) setAdding(false);
    }
  };

  const captureAngles = async (face: TargetFace, number: number) => {
    if (!target || target.kind !== "video" || addingRef.current) return;
    const controller = new AbortController();
    scan.current = controller;
    addingRef.current = true;
    setAdding(true);
    setScanning(true);
    setNote({ text: `Scanning up to ${FACESET_ANGLE_MAX_FRAMES} spaced frames for face ${number}…` });
    try {
      const answer = await api.captureFacesetAngles(setId, target.id, face.id, (job) => {
        if (mounted.current && !controller.signal.aborted) setNote({ text: captureAnglesProgressText(job) });
      }, controller.signal);
      // Closed or cancelled just as the answer came in: the set is not refreshed or changed any more.
      if (controller.signal.aborted) return;
      await loadFacesets();
      if (!mounted.current || controller.signal.aborted) return;
      const foundViews = answer.views.length ? answer.views.join(", ") : "none";
      const missing = answer.missing.length ? ` Missing: ${answer.missing.join(", ")}.` : " All five view groups were found.";
      const timeNote = answer.timed_out ? ` Scan reached the ${FACESET_ANGLE_LIMIT_SECONDS}-second limit.` : "";
      setNote({ text: `Scanned ${answer.scanned} frames and added ${answer.added} clear views (${foundViews}).${missing}${timeNote}` });
    } catch (error) {
      if (!mounted.current) return;
      if (isAbortError(error) || controller.signal.aborted) setNote({ text: "Scan cancelled." });
      else setNote({ text: captureFailureText(error), error: true });
    } finally {
      if (scan.current === controller) scan.current = null;
      addingRef.current = false;
      if (mounted.current) {
        setAdding(false);
        setScanning(false);
      }
    }
  };

  const cancelScan = () => scan.current?.abort();
  const closePicker = () => {
    scan.current?.abort();
    onClose();
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    // The slider and the clip list handle the arrow keys themselves.
    const typing = event.target instanceof HTMLInputElement || event.target instanceof HTMLSelectElement;
    if (!typing && event.key === "ArrowLeft") moveTo(frame - 1);
    if (!typing && event.key === "ArrowRight") moveTo(frame + 1);
  };

  const noteText = note?.text ?? (faces?.length ? "Click a face to add it to the set." : "");

  return (
    <dialog ref={dialog} className="fs-picker" aria-labelledby={titleId} onClose={closePicker} onKeyDown={onKeyDown}
      onClick={(event) => { if (event.target === event.currentTarget) closePicker(); }}>
      <div className="fs-picker-box">
        <header className="fs-picker-head">
          <h2 id={titleId}>Add faces</h2>
          <Button autoFocus={!target} onClick={closePicker}>Close</Button>
        </header>

        {faceset && (
          <div className="fs-picker-bar">
            <div className="fs-picker-bar-fill" style={{ "--fill": `${Math.min(100, (faceset.pictures.length / 20) * 100)}%` } as CSSProperties} />
            <p className="fs-picker-bar-text">
              <strong>{faceset.name}</strong> · {count(faceset.pictures.length)} · 5 to 20 clear pictures work best
            </p>
          </div>
        )}

        {target ? (
          <>
            <div className="fs-picker-clip">
              <label htmlFor={selectId}>Photo or video</label>
              <select id={selectId} value={target.id} autoFocus disabled={scanning} onChange={(event) => pickClip(event.target.value)}>
                {targets.map((item) => (
                  <option key={item.id} value={item.id}>{item.name}{item.kind === "video" ? " (video)" : ""}</option>
                ))}
              </select>
            </div>

            <div className="fs-picker-stage" style={{ "--ratio": target.width / target.height } as CSSProperties}>
              {picture && (
                <img className="fs-picker-frame" src={picture} alt={`${target.name}, frame ${shown.frame + 1}`}
                  onLoad={() => { setLoaded(picture); setFailed(""); }}
                  onError={() => {
                    setFailed(picture);
                    setNote({ text: "This frame could not be shown. Move to a nearby frame and try again.", error: true });
                  }} />
              )}
              {!ready && !frameFailed && <div className="fs-picker-loading">Loading the frame…</div>}
              {faces?.map((face, index) => (
                <button key={face.id} type="button" className="fs-picker-box-mark" style={boxStyle(face, target)}
                  aria-label={`Add face ${index + 1}`} disabled={adding} onClick={() => void addFace(face, index + 1)}>
                  Face {index + 1}
                </button>
              ))}
            </div>

            <div className="fs-picker-controls">
              {/* A photo has one frame; the slider still needs a range to draw. */}
              <Slider emoji="🎞️" label="Frame" value={frame} min={0} max={Math.max(1, last)} step={1} disabled={last === 0 || scanning}
                format={(value) => frameText(value, target)} onChange={moveTo} />
              <Button emoji="⬅️" disabled={frame === 0 || scanning} onClick={() => moveTo(frame - 1)}>Earlier frame</Button>
              <Button emoji="➡️" disabled={frame === last || scanning} onClick={() => moveTo(frame + 1)}>Later frame</Button>
            </div>

            <div className="fs-picker-find">
              <Button look="solid" emoji={finding ? "⏳" : "🔍"} disabled={finding || scanning || !ready} onClick={() => void findFaces()}>
                {finding ? "Looking…" : "Find faces in this frame"}
              </Button>
            </div>
          </>
        ) : (
          <div className="fs-picker-empty">
            <p>Add a photo or video in the studio first. Its Where panel has the button.</p>
          </div>
        )}

        <p className={`fs-picker-note${note?.error ? " fs-picker-note-error" : ""}`} role="status">{noteText}</p>
        {scanning && (
          <div className="fs-picker-find">
            <Button look="soft" emoji="⏹️" onClick={cancelScan}>Cancel scan</Button>
          </div>
        )}

        {faces?.length === 0 && (
          <div className="fs-picker-empty">
            <p>No faces in this frame. Move the frame and find faces again.</p>
          </div>
        )}
        {faces && faces.length > 0 && (
          <ul className="fs-picker-faces">
            {faces.map((face, index) => (
              <li key={face.id}>
                <div className="fs-face">
                  <img className="fs-face-thumb" src={face.thumb} alt="" />
                  <span className="fs-face-label">Face {index + 1}</span>
                  <div className="fs-face-actions">
                    <Button look="soft" disabled={adding} onClick={() => void addFace(face, index + 1)}>Add face</Button>
                    {target?.kind === "video" && <Button look="solid" disabled={adding} onClick={() => void captureAngles(face, index + 1)}>
                      {scanning ? "Scanning…" : "Capture angles"}
                    </Button>}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
        {target?.kind === "video" && <p className="fs-picker-note">Capture samples up to {FACESET_ANGLE_MAX_FRAMES} spaced frames for the clearest frontal, left, right, up, and down views. It stops after {FACESET_ANGLE_LIMIT_SECONDS} seconds and can only save angles that appear in the video.</p>}
      </div>
    </dialog>
  );
}
