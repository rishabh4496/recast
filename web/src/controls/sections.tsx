import { motion } from "motion/react";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { Catalogue, SwapOptions } from "../api/types";
import { isPainted } from "../paint/strokes";
import { useStore } from "../store";
import { Button, Slider, Toggle } from "../ui/ui";
import { Expression } from "./Expression";
import { MaskEditor } from "./MaskEditor";
import { ModelDeck } from "./ModelDeck";
import { CODEC_LINES, CODEC_NAMES, NO_FACE_OPTIONS, RESOLUTIONS } from "./modelInfo";

type SectionProps = { options: SwapOptions; catalogue: Catalogue };

const percent = (value: number) => `${Math.round(value * 100)}%`;

function Divider() {
  return <hr className="ctl-divider" />;
}

type Tile<T> = { value: T; label: string; sub?: string; emoji?: string; hint?: string };

function Tiles<T extends string | number>({ label, value, options, onChange, rows = false }: {
  label: string; value: T; options: Tile<T>[]; onChange: (value: T) => void; rows?: boolean;
}) {
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const selected = options.findIndex((option) => option.value === value);
  const pick = (index: number) => {
    const next = (index + options.length) % options.length;
    onChange(options[next].value);
    buttons.current[next]?.focus();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowRight" || event.key === "ArrowDown") pick(index + 1);
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") pick(index - 1);
    else if (event.key === "Home") pick(0);
    else if (event.key === "End") pick(options.length - 1);
    else return;
    event.preventDefault();
  };
  return (
    <div className={`ctl-tiles${rows ? " ctl-tiles-rows" : ""}`} role="radiogroup" aria-label={label}>
      {options.map((option, index) => {
        const checked = option.value === value;
        return (
          <button
            key={String(option.value)}
            ref={(node) => { buttons.current[index] = node; }}
            type="button"
            role="radio"
            aria-checked={checked}
            tabIndex={checked || (selected < 0 && index === 0) ? 0 : -1}
            title={option.hint}
            className="ctl-tile"
            onClick={() => onChange(option.value)}
            onKeyDown={(event) => onKeyDown(event, index)}
          >
            {option.emoji && <span className="ctl-tile-emoji" aria-hidden>{option.emoji}</span>}
            <span className="ctl-tile-label">{option.label}</span>
            {option.sub && <span className="ctl-tile-sub">{option.sub}</span>}
          </button>
        );
      })}
    </div>
  );
}

function SelectField<T extends string>({ label, value, options, onChange }: {
  label: string; value: T; options: { value: T; label: string; hint: string }[]; onChange: (value: T) => void;
}) {
  const id = useId();
  return (
    <div className="ctl-select-field">
      <label htmlFor={id}>{label}</label>
      <div className="ctl-select-wrap">
        <select id={id} value={value} onChange={(event) => onChange(event.target.value as T)}>
          {options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
        <span className="ctl-select-chevron" aria-hidden>▾</span>
      </div>
    </div>
  );
}

function Caption({ children }: { children: ReactNode }) {
  return <p className="ctl-caption">{children}</p>;
}

export function FaceSection({ options, catalogue }: SectionProps) {
  const setOption = useStore((s) => s.setOption);
  const noFace = NO_FACE_OPTIONS.find((option) => option.value === options.no_face) ?? NO_FACE_OPTIONS[0];
  const selectedMode = options.mode === "selected";
  return (
    <div className="ctl-section">
      <div className="ctl-group">
        <h4 className="ctl-label">Face swapper</h4>
        <ModelDeck label="Face swapper" kind="swappers" models={catalogue.swappers} value={options.swapper} layout="rows"
          onChange={(id) => setOption("swapper", id as SwapOptions["swapper"])} />
        <p className="ctl-note"><span aria-hidden>⚠️ </span>Model weights are for non-commercial use.</p>
      </div>

      <div className="ctl-group">
        <h4 className="ctl-label">Resolution</h4>
        <Tiles
          label="Resolution"
          value={options.resolution}
          options={RESOLUTIONS.map((r) => ({ value: r.value, label: r.label, sub: r.word, hint: r.hint }))}
          onChange={(value) => setOption("resolution", value)}
        />
        <Caption>{RESOLUTIONS.find((item) => item.value === options.resolution)?.hint ?? "How much detail to build into the new face."}</Caption>
      </div>

      <Slider label="Likeness strength" emoji="🎯" value={options.swap_steps} min={1} max={5} step={1}
        format={(value) => `${value} of 5`} hint="Higher values repeat the swap pass more often and take longer."
        onChange={(value) => setOption("swap_steps", value)} />
      <Caption>More passes do not guarantee a closer match.</Caption>

      <Divider />

      <Slider label="Face certainty needed" emoji="🔍" value={options.detection_threshold} min={0.3} max={0.8} step={0.05}
        format={percent} hint="How sure Recast must be that it is a face. Higher finds fewer faces."
        onChange={(value) => setOption("detection_threshold", value)} />
      <Caption>How sure Recast must be that it is a face.</Caption>

      <div className={selectedMode ? undefined : "ctl-muted"}>
        <Slider label="Recognise chosen person" emoji="🎯" value={options.max_face_distance} min={0.01} max={1} step={0.01}
          format={(value) => value.toFixed(2)} hint="How similar a person must look to be recognised as the chosen one. Higher is more relaxed."
          onChange={(value) => setOption("max_face_distance", value)} />
        <Caption>
          {selectedMode
            ? "How similar a person must look to be recognised as the chosen one. Higher lets more faces match."
            : "How similar a person must look to be recognised as the chosen one. Only used with “Pick each”."}
        </Caption>
      </div>

      <div className="ctl-group ctl-toggles">
        <Toggle label="Look for sideways faces" emoji="🔄" checked={options.auto_rotate} hint="Also checks rotated angles to find faces that are tilted or upside down."
          onChange={(value) => setOption("auto_rotate", value)} />
        <Caption>Checks rotated versions of a frame too. This can find tilted faces, with extra detection work.</Caption>
        <Toggle label="Match the head angle" emoji="🧊" checked={options.match_pose} hint="Warps the source face to fit the angle of the head. Helps with side profiles."
          onChange={(value) => setOption("match_pose", value)} />
        <Caption>Warps the source to fit the target head angle. A large pose difference can still look less natural.</Caption>
        <Toggle label="Best pose from a face set" emoji="🎞️" checked={options.source_bank} hint="Use the picture of a face set that fits the pose best."
          onChange={(value) => setOption("source_bank", value)} />
        <Caption>Chooses a matching reference from the selected face set. It needs useful angle variation in that set.</Caption>
      </div>

      <Divider />

      <SelectField label="When no face is found" value={options.no_face} options={NO_FACE_OPTIONS}
        onChange={(value) => setOption("no_face", value)} />
      <Caption>{noFace.hint}</Caption>
      {options.no_face === "skip" && <p className="ctl-note"><span aria-hidden>✂️ </span>Frames without a face are removed from the video.</p>}
      {(options.no_face === "keep" || options.no_face === "retry_rotated") && (
        <Toggle label="Skip stretches without a face" emoji="⏩" checked={options.skip_faceless} hint="Scans the video first and writes frames with nobody to swap as they are. Faster for videos with long stretches without a face."
          onChange={(value) => setOption("skip_faceless", value)} />
      )}
    </div>
  );
}

export function EnhanceSection({ options, catalogue }: SectionProps) {
  const setOption = useStore((s) => s.setOption);
  const off = options.enhancer === "none";
  return (
    <div className="ctl-section">
      <ModelDeck label="Enhancer" kind="enhancers" models={catalogue.enhancers} value={options.enhancer}
        onChange={(id) => setOption("enhancer", id as SwapOptions["enhancer"])} />
      <div className="ctl-group">
        <Slider label="Enhancement strength" emoji="🎚️" value={options.enhancer_blend} min={0} max={1} step={0.01}
          format={percent} disabled={off} hint="How much of the enhanced face is blended in. Lower keeps more of the raw swap."
          onChange={(value) => setOption("enhancer_blend", value)} />
        <Caption>{off ? "Pick an enhancer above to set its strength." : "How much of the enhanced face is blended in. Lower keeps more of the raw swap."}</Caption>
      </div>
      <div className="ctl-group">
        <Slider label="Match the light" emoji="🌗" value={options.match_light} min={0} max={1} step={0.01}
          format={percent} hint="Gives the new face the light and skin tone of the scene."
          onChange={(value) => setOption("match_light", value)} />
        <Caption>Gives the new face the light and skin tone of the scene, also in black and white films.</Caption>
      </div>
      <div className="ctl-group ctl-toggles">
        <Toggle label="Steady video" emoji="🎥" checked={options.steady_video}
          hint="Less flicker in the face in videos. A little slower. Not visible in the still preview."
          onChange={(value) => setOption("steady_video", value)} />
      </div>
    </div>
  );
}

/** mask_text is saved after typing pauses, so the preview does not fire on every key. */
function MaskTextInput({ value }: { value: string }) {
  const id = useId();
  const setOption = useStore((s) => s.setOption);
  const [text, setText] = useState(value);
  const pushed = useRef(value);
  const latestText = useRef(text);
  const latestSetOption = useRef(setOption);
  latestText.current = text;
  latestSetOption.current = setOption;

  useEffect(() => {
    if (value !== pushed.current) {
      pushed.current = value;
      setText(value);
    }
  }, [value]);

  useEffect(() => {
    if (text === pushed.current) return;
    const timer = window.setTimeout(() => {
      if (text === pushed.current) return;
      pushed.current = text;
      setOption("mask_text", text);
    }, 450);
    return () => window.clearTimeout(timer);
  }, [text, setOption]);

  useEffect(() => () => {
    if (latestText.current !== pushed.current) {
      pushed.current = latestText.current;
      latestSetOption.current("mask_text", latestText.current);
    }
  }, []);

  const flush = () => {
    if (text === pushed.current) return;
    pushed.current = text;
    setOption("mask_text", text);
  };

  return (
    <motion.div className="ctl-clip-field" initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.22 }}>
      <label htmlFor={id}>What to keep</label>
      <input id={id} type="text" value={text} maxLength={300} placeholder="cup, hands, hair" spellCheck={false}
        autoComplete="off" onChange={(event) => setText(event.target.value)} onBlur={flush}
        onKeyDown={(event) => { if (event.key === "Enter") flush(); }} />
      <p className="ctl-caption">Describe the things that should stay untouched, separated by commas.</p>
    </motion.div>
  );
}

export function MaskSection({ options, catalogue }: SectionProps) {
  const setOption = useStore((s) => s.setOption);
  const targetId = useStore((s) => s.targetId), viewing = useStore((s) => s.viewing);
  const painted = useStore((s) => Boolean(s.targetId && isPainted(s.paint[s.targetId])));
  const setPaintMode = useStore((s) => s.setPaintMode);
  return (
    <div className="ctl-section">
      <ModelDeck label="Mask" kind="masks" models={catalogue.masks} value={options.mask}
        onChange={(id) => setOption("mask", id as SwapOptions["mask"])} layout="rows" />
      {options.mask === "clip" && <MaskTextInput value={options.mask_text} />}

      <Divider />

      <Toggle label="Restore the original mouth" emoji="👄" checked={options.restore_mouth}
        hint="Keeps the target's own mouth over the swap, so speech and expressions look natural."
        onChange={(value) => setOption("restore_mouth", value)} />
      <p className="ctl-caption">{painted ? "This file has painted masks. They come on top of the mask above." : "Paint over glasses, hair or a hand to keep them as they were."}</p>
      <Button emoji="🖌️" disabled={!targetId || Boolean(viewing)} onClick={() => setPaintMode(true)}>Paint on the picture</Button>
      <MaskEditor options={options} />
    </div>
  );
}

export function ExpressionSection({ options }: SectionProps) {
  return (
    <div className="ctl-section">
      <Expression options={options} />
    </div>
  );
}

const IMAGE_FORMATS: Tile<SwapOptions["image_format"]>[] = [
  { value: "png", label: "PNG", sub: "lossless", hint: "PNG — keeps every pixel, largest files" },
  { value: "jpg", label: "JPG", sub: "smaller", hint: "JPG — lossy compression can reduce detail for smaller files" },
  { value: "webp", label: "WebP", sub: "modern", hint: "WebP can be lossy or lossless; support depends on the app" },
];

const VIDEO_FORMATS: Tile<SwapOptions["video_format"]>[] = [
  { value: "mp4", label: "MP4", sub: "broad support", hint: "MP4 is widely supported; playback still depends on the chosen codec" },
  { value: "mkv", label: "MKV", sub: "flexible", hint: "MKV supports many codecs; player support varies" },
  { value: "webm", label: "WebM", sub: "web focused", hint: "WebM is designed for web playback; support varies by player" },
];

export function OutputSection({ options, catalogue }: SectionProps) {
  const setOption = useStore((s) => s.setOption);
  const quality = 51 - options.video_quality; // stored 0 is best; shown with best on the right
  const codecs = catalogue.codecs[options.video_format].map((id) => ({
    value: id, label: CODEC_NAMES[id], sub: CODEC_LINES[id], hint: `${CODEC_NAMES[id]}: ${CODEC_LINES[id]}`,
  }));
  return (
    <div className="ctl-section">
      <div className="ctl-group">
        <h4 className="ctl-label">Photos</h4>
        <Tiles label="Image format" value={options.image_format} options={IMAGE_FORMATS}
          onChange={(value) => setOption("image_format", value)} />
      </div>

      <Divider />

      <div className="ctl-group">
        <h4 className="ctl-label">Videos</h4>
        <Tiles label="Video format" value={options.video_format} options={VIDEO_FORMATS}
          onChange={(value) => setOption("video_format", value)} />
        <Tiles label="Video encoder" value={options.video_codec} options={codecs} rows
          onChange={(value) => setOption("video_codec", value)} />
      </div>

      <div className="ctl-group">
        <Slider label="Quality" emoji="🎚️" value={quality} min={0} max={51} step={1} format={String}
          hint="Moving right keeps more encoded detail and usually makes larger files. The final size depends on the clip and encoder."
          onChange={(value) => setOption("video_quality", 51 - value)} />
        <div className="ctl-scale" aria-hidden="true"><span>Smaller file</span><span>Best looking</span></div>
      </div>

      <Toggle label="Keep the sound" emoji="🔊" checked={options.keep_audio} hint="Keep the original audio in videos."
        onChange={(value) => setOption("keep_audio", value)} />
    </div>
  );
}
