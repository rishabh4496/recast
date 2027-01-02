import { useEffect, useRef, useState, type ChangeEvent, type CSSProperties, type DragEvent } from "react";
import { frameUrl } from "../api/client";
import type { Target } from "../api/types";
import { Button, IconButton } from "../ui/ui";
import { CropFrame } from "./CropFrame";
import { Layer } from "./Layer";
import { cropBox, outputSize, totalSeconds, turnedSize, type Clip, type Size } from "./model";
import { Player } from "./Player";
import { useEditor, useHere, useTargets } from "./store";
import { formatClock } from "./track";
import "./stage.css";

type Still = { url: string; clip: Clip; target: Target; frame: number };

export function EditStage() {
  const targets = useTargets(), here = useHere(), clips = useEditor((s) => s.clips), out = useEditor((s) => s.out);
  const playing = useEditor((s) => s.playing), cropping = useEditor((s) => s.cropping);
  const [live, setLive] = useState(false); // a video is on show; after pausing it stays until the same frame has come as a picture
  const target = (here.clip && targets.get(here.clip.target_id)) ?? null, size = outputSize({ clips, out }, targets);
  const { still, failed } = useStill(here.clip, target, here.frame, !playing || !live);
  const current = still !== null && still.clip.key === here.clip?.key && still.frame === here.frame;
  useEffect(() => {
    if (!playing && (current || cropping || !target || target.kind === "image" || failed)) setLive(false);
  }, [playing, current, cropping, target, failed]);

  const drop = (event: DragEvent) => {
    event.preventDefault();
    const files = [...event.dataTransfer.files];
    if (!files.length) return;
    void useEditor.getState().addFiles(files);
  };
  // The picture of another part comes with its own turn and crop, the one of this part follows every change.
  const clip = still?.clip.key === here.clip?.key ? here.clip : (still?.clip ?? null);
  return (
    <section className="panel edit-stage" aria-label="Picture" onDragOver={(event) => event.preventDefault()} onDrop={drop}>
      <header className="edit-stage-head">
        <h2><span aria-hidden>🖼️</span> Picture</h2>
        {size && <span className="edit-fact">{size.width}×{size.height}{target?.kind === "video" && ` · ${formatClock(totalSeconds(clips, targets), true)}`}</span>}
      </header>
      {!size || !here.clip || !target ? <Empty /> : cropping ? <CropView clip={here.clip} target={target} still={still} /> : (
        <Frame size={size}>
          {still && clip && !live && <Layer clip={clip} target={still.target} output={size} fit={out.fit}><img src={still.url} alt="Your edit at the playhead" draggable={false} /></Layer>}
          {target.kind === "video" && <Player output={size} visible={live} onLive={setLive} />}
        </Frame>
      )}
      {here.clip && target && (cropping ? <CropBar clip={here.clip} target={target} /> : <Transport photo={target.kind === "image"} />)}
    </section>
  );
}

/** The largest box of this shape that fits in the panel. */
function Frame({ size, className = "edit-output", children }: { size: Size; className?: string; children: React.ReactNode }) {
  return <div className="edit-room"><div className={className} style={{ "--ratio": size.width / size.height } as CSSProperties}>{children}</div></div>;
}

function CropView({ clip, target, still }: { clip: Clip; target: Target; still: Still | null }) {
  const size = turnedSize(clip, target);
  return (
    <Frame size={size} className="edit-output is-cropping">
      {still?.clip.key === clip.key && (
        <Layer clip={{ ...clip, crop: null }} target={target} output={size} fit="bars"><img src={still.url} alt="The whole picture" draggable={false} /></Layer>
      )}
      <CropFrame clip={clip} target={target} />
    </Frame>
  );
}

function CropBar({ clip, target }: { clip: Clip; target: Target }) {
  const { width, height } = cropBox(clip, target), { changeClip, setCropping } = useEditor.getState();
  return (
    <div className="edit-bar">
      <span className="edit-fact edit-bar-first">✂️ {width}×{height}</span>
      <Button disabled={!clip.crop} onClick={() => changeClip(clip.key, { crop: null })}>Whole picture</Button>
      <Button look="solid" onClick={() => setCropping(false)}>Done</Button>
    </div>
  );
}

function Transport({ photo }: { photo: boolean }) {
  const playing = useEditor((s) => s.playing), busy = useEditor((s) => s.busy !== null), { setPlaying, step, saveFrame } = useEditor.getState();
  return (
    <div className="edit-bar">
      {!photo && (
        <>
          <IconButton emoji="⏮️" text="Back" label="One frame back (←)" onClick={() => step(-1)} />
          <IconButton emoji={playing ? "⏸️" : "▶️"} text={playing ? "Pause" : "Play"} label={playing ? "Pause (Space)" : "Play the edit (Space)"} onClick={() => setPlaying(!playing)} />
          <IconButton emoji="⏭️" text="Next" label="One frame forward (→)" onClick={() => step(1)} />
          <Clock />
        </>
      )}
      <div className="edit-frame-to" role="group" aria-label="Save this frame">
        <span className="edit-fact">This frame:</span>
        <IconButton emoji="📸" text="Photo" label="Save this frame as a photo" disabled={busy} onClick={() => void saveFrame("photo")} />
        <IconButton emoji="🎬" text="Swap it" label="Put this frame among your files, to swap it" disabled={busy} onClick={() => void saveFrame("target")} />
        <IconButton emoji="🎭" text="Use face" label="Use the faces in this frame as source faces" disabled={busy} onClick={() => void saveFrame("face")} />
      </div>
    </div>
  );
}

function Clock() {
  const time = useEditor((s) => s.time), clips = useEditor((s) => s.clips), targets = useTargets();
  return <span className="edit-fact edit-bar-first">{formatClock(time, true)} / {formatClock(totalSeconds(clips, targets), true)}</span>;
}

function Empty() {
  const input = useRef<HTMLInputElement>(null), adding = useEditor((s) => s.busy === "adding");
  const pick = (event: ChangeEvent<HTMLInputElement>) => {
    void useEditor.getState().addFiles([...(event.target.files ?? [])]);
    event.target.value = "";
  };
  return (
    <div className="edit-empty">
      <span aria-hidden>✂️</span>
      <p>Drop photos or videos here to cut, join, crop, turn or speed them up. Your files stay as they are.</p>
      <Button look="solid" emoji="➕" disabled={adding} onClick={() => input.current?.click()}>{adding ? "Adding…" : "Choose files"}</Button>
      <input ref={input} type="file" accept="image/*,video/*,.mkv,.avi" multiple hidden onChange={pick} />
    </div>
  );
}

/** The frame as a picture, once decoded. Loads one at a time and always goes on with the newest wish, so scrubbing stays live. */
function useStill(clip: Clip | null, target: Target | null, frame: number, wanted: boolean): { still: Still | null; failed: boolean } {
  const [still, setStill] = useState<Still | null>(null);
  const [failed, setFailed] = useState(false);
  const wish = useRef<Still | null>(null), busy = useRef(false), alive = useRef(true), wantedRef = useRef(wanted);
  wantedRef.current = wanted;
  const key = clip?.key;
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; wish.current = null; };
  }, []);
  useEffect(() => {
    if (!clip || !target) {
      wish.current = null;
      setStill(null);
      setFailed(false);
      return;
    }
    if (!wanted) {
      wish.current = null;
      return;
    }
    wish.current = { url: frameUrl(target.id, frame), clip, target, frame };
    setFailed(false);
    const load = async () => {
      const next = wish.current;
      if (!alive.current || !wantedRef.current || busy.current || !next) return;
      busy.current = true;
      const image = new Image();
      image.src = next.url;
      const loaded = await image.decode().then(() => true, () => false);
      busy.current = false;
      if (!alive.current) return;
      if (loaded && wish.current) {
        if (next === wish.current || wantedRef.current) setStill(next);
        setFailed(false);
      } else if (!loaded && wish.current === next) {
        setFailed(true);
      }
      if (wish.current && wish.current !== next && wantedRef.current) void load();
    };
    void load();
  }, [wanted, key, target, frame]); // eslint-disable-line react-hooks/exhaustive-deps
  return { still: clip ? still : null, failed };
}
