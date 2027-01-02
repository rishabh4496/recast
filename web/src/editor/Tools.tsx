import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { useStore } from "../store";
import { Button, Panel, Segmented, Slider, Toggle } from "../ui/ui";
import { cropBox, cropToShape, mirrorClip, outputSize, seconds, SPEEDS, turnClip, turnedSize, type Output, type SizeChoice } from "./model";
import { clock, SavePanel } from "./SavePanel";
import { useEditor, useSelected, useTargets } from "./store";
import "./tools.css";

type Choice<T> = { value: T; label: string; hint?: string };
type Shape = number | "free" | "original";

const SHAPES: Choice<Shape>[] = [
  { value: "free", label: "Free", hint: "Choose the crop yourself" },
  { value: "original", label: "Original", hint: "The whole picture, no crop" },
  { value: 16 / 9, label: "16:9" }, { value: 9 / 16, label: "9:16" }, { value: 1, label: "1:1" },
  { value: 4 / 3, label: "4:3" }, { value: 4 / 5, label: "4:5" },
];
const SPEED_PICKS: Choice<number>[] = [0.5, 1, 2].map((value) => ({ value, label: `${value}×` }));
const SIZES: Choice<SizeChoice>[] = [
  { value: "original", label: "Original" }, { value: 2160, label: "4K" }, { value: 1440, label: "1440p" }, { value: 1080, label: "1080p" },
  { value: 720, label: "720p" }, { value: 480, label: "480p" }, { value: "custom", label: "Own size" },
];
const PHOTO_FORMATS: Choice<Output["photo"]>[] = [
  { value: "png", label: "PNG", hint: "Keeps every pixel, largest files" }, { value: "jpg", label: "JPG" },
  { value: "webp", label: "WebP", hint: "Small files" },
];
const VIDEO_FORMATS: Choice<Output["format"]>[] = [
  { value: "mp4", label: "MP4", hint: "Plays almost anywhere" }, { value: "webm", label: "WebM", hint: "Made for the web" },
  { value: "gif", label: "GIF", hint: "No sound, large files" },
];
const QUALITY: Choice<Output["quality"]>[] = [
  { value: "high", label: "Best", hint: "Sharpest, biggest files" }, { value: "medium", label: "Balanced" },
  { value: "small", label: "Small", hint: "Smallest files" },
];
const SIDE = { min: 16, max: 7680 };
const clampSide = (value: number) => Math.min(SIDE.max, Math.max(SIDE.min, Math.round(value)));
const percent = (value: number) => `${Math.round(value * 100)}%`;

// The speed slider moves in equal ratios, so 0.5× to 1× takes as much room as 1× to 2×.
const MIN_SPEED = SPEEDS[0];
const toPosition = (speed: number) => Math.log2(speed / MIN_SPEED) / 4;
const toSpeed = (position: number) => MIN_SPEED * 2 ** (position * 4);
/** Close to one of the marks, the speed goes to the mark. */
const snapSpeed = (speed: number) => SPEEDS.find((mark) => Math.abs(Math.log2(speed / mark)) < 0.03) ?? Math.round(speed * 1000) / 1000;
const speedText = (speed: number) => `${Number(speed.toFixed(2))}×`;

const store = () => useEditor.getState();

export function Tools() {
  const hasParts = useEditor((s) => s.clips.length > 0);
  const sliderHeldRef = useRef(false);
  const holdTimerRef = useRef<number | null>(null);
  // A drag of a slider is one undo step, however long it takes. The last move can come just after the release.
  useEffect(() => {
    const end = () => {
      if (!sliderHeldRef.current) return;
      if (holdTimerRef.current !== null) clearTimeout(holdTimerRef.current);
      holdTimerRef.current = window.setTimeout(() => {
        holdTimerRef.current = null;
        if (!sliderHeldRef.current) return;
        sliderHeldRef.current = false;
        useEditor.getState().hold(false);
      }, 50);
    };
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
    return () => {
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      if (holdTimerRef.current !== null) { clearTimeout(holdTimerRef.current); holdTimerRef.current = null; }
      if (sliderHeldRef.current) { sliderHeldRef.current = false; useEditor.getState().hold(false); }
    };
  }, []);
  return (
    <Panel className="edit-tools">
      <div className="tool-body" onPointerDown={(event) => {
        if (event.button === 0 && (event.target as Element).matches?.("input[type=range]")) {
          if (holdTimerRef.current !== null) { clearTimeout(holdTimerRef.current); holdTimerRef.current = null; }
          sliderHeldRef.current = true;
          useEditor.getState().hold(true);
        }
      }}>
        <PartHead />
        {PART_SECTIONS.map((Part, index) => <Part key={index} />)}
        {hasParts && (
          <>
            <hr className="tool-divider" />
            <h2 className="tool-group">The whole result</h2>
            {RESULT_SECTIONS.map((Result, index) => <Result key={index} />)}
          </>
        )}
      </div>
      <SavePanel />
    </Panel>
  );
}

/** The sections about the selected part, then the ones about the whole result. Add a section here. */
const PART_SECTIONS = [CropSection, SpeedSection, VolumeSection, CopySection];
const RESULT_SECTIONS = [SizeSection, SoundSection, FileSection];

/** The part the tools change, its file, and where it sits in the edit. */
function usePart() {
  const { clip, target } = useSelected();
  const index = useEditor((s) => s.clips.findIndex((other) => other.key === s.selected));
  const count = useEditor((s) => s.clips.length);
  return { clip, target, index, count };
}

function PartHead() {
  const { clip, target, index, count } = usePart();
  if (!clip || !target) return <p className="tool-empty">Add a file to start editing.</p>;
  return (
    <header className="tool-part">
      <h2 title={target.name}><span aria-hidden>🎬</span> {target.name}</h2>
      <p>Part {index + 1} of {count}</p>
    </header>
  );
}

function Section({ emoji, title, children }: { emoji: string; title: string; children: ReactNode }) {
  const id = useId();
  return (
    <section className="tool-section" aria-labelledby={id}>
      <h3 id={id}><span aria-hidden>{emoji}</span> {title}</h3>
      {children}
    </section>
  );
}

/** Choices that wrap onto as many lines as they need. The one that is chosen is pressed. */
function Chips<T extends string | number>({ label, value, options, onChange }: {
  label: string; value: T; options: Choice<T>[]; onChange: (value: T) => void;
}) {
  return (
    <div className="tool-chips" role="group" aria-label={label}>
      {options.map((option) => (
        <button key={String(option.value)} type="button" className="tool-chip" aria-pressed={option.value === value}
          title={option.hint} onClick={() => onChange(option.value)}>
          {option.label}
        </button>
      ))}
    </div>
  );
}

function CropSection() {
  const { clip, target } = usePart();
  const cropping = useEditor((s) => s.cropping), shape = useEditor((s) => s.shape);
  if (!clip || !target) return null;
  const current: Shape = cropping || clip.crop ? (SHAPES.find(({ value }) => shape && Math.abs(Number(value) - shape) < 1e-6)?.value ?? shape ?? "free") : "original";
  const turn = (quarter: 1 | -1) => {
    store().changeClip(clip.key, turnClip(clip, quarter));
    if (cropping || clip.crop !== null) store().setShape(shape && 1 / shape); // 16:9 lies on its side now
  };

  const pickShape = (value: Shape) => {
    if (value === "original") {
      if (clip.crop !== null) store().changeClip(clip.key, { crop: null });
      store().setShape(null);
      store().setCropping(false);
      return;
    }
    store().setShape(value === "free" ? null : value);
    if (value !== "free") store().changeClip(clip.key, { crop: cropToShape(clip, target, value) });
    store().setCropping(true);
  };

  return (
    <Section emoji="✂️" title="Crop and turn">
      <div className="tool-row">
        <Button emoji="↺" onClick={() => turn(-1)}>Turn left</Button>
        <Button emoji="↻" onClick={() => turn(1)}>Turn right</Button>
        <Button emoji="↔️" className="tool-press" aria-pressed={clip.mirror}
          onClick={() => store().changeClip(clip.key, mirrorClip(clip, "mirror"))}>
          Mirror
        </Button>
        <Button emoji="↕️" className="tool-press" aria-pressed={clip.flip} onClick={() => store().changeClip(clip.key, mirrorClip(clip, "flip"))}>
          Flip
        </Button>
      </div>
      <p className="tool-label">Crop shape</p>
      <Chips label="Crop shape" value={current} options={SHAPES} onChange={pickShape} />
      <div className="tool-row">
        <Button emoji="🔲" className="tool-press" aria-pressed={cropping} onClick={() => {
          if (cropping && clip.crop === null) store().setShape(null);
          store().setCropping(!cropping);
        }}>Crop</Button>
        {clip.crop && <Button look="ghost" onClick={() => pickShape("original")}>Whole picture</Button>}
      </div>
    </Section>
  );
}

function SpeedSection() {
  const { clip, target } = usePart();
  const targets = useTargets();
  if (!clip || !target || target.kind === "image") return null;
  return (
    <Section emoji="⏩" title="Speed">
      {/* One step is about 3%, more than the snap to a mark, so the arrow keys can leave a mark too. */}
      <Slider label="Slower or faster" value={toPosition(clip.speed)} min={0} max={1} step={0.01} format={(position) => speedText(toSpeed(position))}
        hint="Slide for any speed from 0.25× to 4×"
        onChange={(position) => store().changeClip(clip.key, { speed: snapSpeed(toSpeed(position)) }, "speed")} />
      <p className="tool-label">Quick pick</p>
      <Chips label="Quick pick" value={clip.speed} options={SPEED_PICKS} onChange={(speed) => store().changeClip(clip.key, { speed })} />
      <p className="tool-note">New length: {clock(seconds(clip, targets))}</p>
    </Section>
  );
}

function VolumeSection() {
  const { clip, target } = usePart();
  const keepSound = useEditor((s) => s.out.keepSound);
  if (!clip || !target || target.kind === "image") return null;
  const muted = clip.volume === 0;
  return (
    <Section emoji="🔊" title="Volume of this part">
      <Slider label="Volume" value={clip.volume} min={0} max={2} step={0.01} format={percent} disabled={!keepSound}
        onChange={(volume) => store().changeClip(clip.key, { volume }, "volume")} />
      <div className="tool-row">
        <Button emoji={muted ? "🔇" : "🔈"} className="tool-press" aria-pressed={muted} disabled={!keepSound}
          onClick={() => store().changeClip(clip.key, { volume: muted ? 1 : 0 })}>
          Mute
        </Button>
      </div>
      {!keepSound && <p className="tool-note">Turn on “Original sound” below to change the volume.</p>}
    </Section>
  );
}

function CopySection() {
  const { clip, target, count } = usePart();
  const clips = useEditor((s) => s.clips), targets = useTargets();
  if (!clip || !target || count < 2) return null;
  // The crop only fits when every part comes out of the turn with the same picture size.
  const sameSize = clips.every((other) => {
    const file = targets.get(other.target_id);
    if (!file) return false;
    const turned = turnedSize(clip, file), wanted = turnedSize(clip, target);
    return turned.width === wanted.width && turned.height === wanted.height;
  });
  const copy = () => {
    const { speed, volume, turn, mirror, flip } = clip;
    store().changeAll({ speed, volume, turn, mirror, flip, ...(sameSize ? { crop: clip.crop } : {}) });
    useStore.getState().toast(`Copied to all ${count} parts`, "success");
  };
  return (
    <Section emoji="👥" title="All parts">
      <div className="tool-row">
        <Button emoji="📋" onClick={copy}>Use for all parts</Button>
      </div>
      <p className="tool-note">
        {sameSize ? "Copies speed, volume, turn, mirror, flip and the crop." : "Copies speed, volume, turn, mirror and flip. Crops stay as they are."}
      </p>
    </Section>
  );
}

function SizeSection() {
  const clips = useEditor((s) => s.clips), out = useEditor((s) => s.out), targets = useTargets();
  const [lock, setLock] = useState(true);
  const lockedRatio = useRef<number | null>(null);
  const lastWritten = useRef<{ width: number; height: number } | null>(null);
  useEffect(() => {
    if (out.size !== "custom") { lastWritten.current = null; return; }
    const last = lastWritten.current;
    if (last && (last.width !== out.width || last.height !== out.height)) {
      lockedRatio.current = out.height / out.width;
      lastWritten.current = { width: out.width, height: out.height };
    }
  }, [out.size, out.width, out.height]);
  if (!clips.length) return null;
  const size = outputSize({ clips, out }, targets);
  const original = outputSize({ clips, out: { ...out, size: "original" } }, targets);
  if (!size || !original) return null;
  const area = size.width * size.height, base = original.width * original.height;
  // The result shape is the first part's; a part of another shape gets bars or is cut.
  const mixed = clips.some((clip) => {
    const file = targets.get(clip.target_id);
    if (!file) return false;
    const box = cropBox(clip, file);
    return Math.abs((box.width / box.height) / (size.width / size.height) - 1) > 0.02;
  });

  const pickSize = (choice: SizeChoice) => {
    if (choice === "custom" && out.size !== "custom") {
      lockedRatio.current = original.height / original.width;
      lastWritten.current = { width: original.width, height: original.height };
      return store().setOut({ size: choice, width: original.width, height: original.height });
    }
    store().setOut({ size: choice });
  };
  const setSide = (side: "width" | "height", value: number) => {
    const { width, height } = store().out;
    const ratio = lock ? (lockedRatio.current ?? (height / width)) : (height / width);
    if (lock) lockedRatio.current = ratio;
    const next = side === "width"
      ? { width: value, height: lock ? clampSide(value * ratio) : height }
      : { width: lock ? clampSide(value / ratio) : width, height: value };
    lastWritten.current = next;
    store().setOut({ size: "custom", ...next });
  };

  return (
    <Section emoji="📐" title="Size">
      <Chips label="Size" value={out.size} options={SIZES} onChange={pickSize} />
      <p className="tool-outcome">Result: <strong className="tool-mono">{size.width}×{size.height}</strong></p>
      {out.size === "custom" && (
        <>
          <div className="tool-own">
            <SideField label="Width" value={out.width} onCommit={(width) => setSide("width", width)} />
            <span className="tool-times" aria-hidden>×</span>
            <SideField label="Height" value={out.height} onCommit={(height) => setSide("height", height)} />
          </div>
          <Toggle label="Keep the shape" emoji="🔗" checked={lock} onChange={(on) => { if (on) lockedRatio.current = store().out.height / store().out.width; setLock(on); }} hint="Changing one side changes the other to match" />
        </>
      )}
      {area > base && <p className="tool-note">Larger than the original: it will not get sharper.</p>}
      {area < base && <p className="tool-note">Smaller sizes also swap faster.</p>}
      {mixed && (
        <>
          <p className="tool-label">Other shapes</p>
          <Segmented label="Other shapes" value={out.fit} onChange={(fit) => store().setOut({ fit })} options={[
            { value: "bars", label: "Black bars", hint: "Nothing is cut off" },
            { value: "fill", label: "Fill and cut", hint: "Fills the frame, cutting off the edges" },
          ]} />
          <p className="tool-note">Some parts have another shape than the result.</p>
        </>
      )}
    </Section>
  );
}

/** The typed size is applied when Enter is pressed or the field is left, not on every key. */
function SideField({ label, value, onCommit }: { label: string; value: number; onCommit: (value: number) => void }) {
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    if (draft === null) return;
    setDraft(null);
    const typed = Number(draft);
    if (draft.trim() !== "" && Number.isFinite(typed)) {
      const clamped = clampSide(typed);
      if (clamped !== value) onCommit(clamped);
    }
  };
  return (
    <div className="tool-side">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="number" inputMode="numeric" min={SIDE.min} max={SIDE.max} step={1} value={draft ?? value}
        onChange={(event) => setDraft(event.target.value)} onBlur={commit}
        onKeyDown={(event) => { if (event.key === "Enter") commit(); }} />
    </div>
  );
}

function SoundSection() {
  const { target } = usePart();
  const out = useEditor((s) => s.out), busy = useEditor((s) => s.busy);
  const file = useRef<HTMLInputElement>(null);
  if (!target || target.kind === "image") return null;
  const { music } = out;
  return (
    <Section emoji="🎵" title="Sound">
      <Toggle label="Original sound" emoji="🔊" checked={out.keepSound} hint="The sound that comes with the videos"
        onChange={(keepSound) => store().setOut({ keepSound })} />
      {music ? (
        <div className="tool-music">
          <div className="tool-music-top">
            <strong title={music.sound.name}>🎶 {music.sound.name}</strong>
            <span>{clock(music.sound.duration)}</span>
          </div>
          <Slider label="Music volume" value={music.volume} min={0} max={2} step={0.01} format={percent}
            onChange={(volume) => store().setOut({ music: { ...music, volume } }, "music volume")} />
          <Toggle label="Repeat until the end" checked={music.loop} onChange={(loop) => store().setOut({ music: { ...music, loop } })} />
          <div className="tool-row">
            <Button look="ghost" emoji="🗑️" onClick={() => store().setOut({ music: null })}>Remove</Button>
          </div>
        </div>
      ) : (
        <div className="tool-row">
          <Button emoji="🎶" disabled={busy === "sound"} onClick={() => file.current?.click()}>
            {busy === "sound" ? "Adding music…" : "Add music"}
          </Button>
        </div>
      )}
      <input ref={file} type="file" accept="audio/*,video/*" hidden onChange={(event) => {
        const picked = event.target.files?.[0];
        event.target.value = "";
        if (picked) store().addMusic(picked);
      }} />
    </Section>
  );
}

function FileSection() {
  const { target } = usePart();
  const out = useEditor((s) => s.out);
  if (!target) return null;
  const photo = target.kind === "image";
  // PNG is lossless and a GIF has its own palette, so quality does nothing for them.
  const quality = photo ? out.photo !== "png" : out.format !== "gif";
  return (
    <Section emoji="💾" title="File">
      <p className="tool-label">Format</p>
      {photo ? (
        <Segmented label="Picture format" value={out.photo} options={PHOTO_FORMATS}
          onChange={(photo) => store().setOut({ photo })} />
      ) : (
        <Segmented label="Video format" value={out.format} options={VIDEO_FORMATS} onChange={(format) => store().setOut({ format })} />
      )}
      {!photo && out.format === "gif" && <p className="tool-note">A GIF has no sound and gets large quickly.</p>}
      {quality && (
        <>
          <p className="tool-label">Quality</p>
          <Segmented label="Quality" value={out.quality} options={QUALITY} onChange={(value) => store().setOut({ quality: value })} />
        </>
      )}
    </Section>
  );
}
