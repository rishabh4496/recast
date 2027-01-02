import { useMemo, useState, type KeyboardEvent } from "react";
import type { SwapOptions } from "../api/types";
import { CODEC_LINES, CODEC_NAMES, NO_FACE_OPTIONS, RESOLUTIONS, modelCards } from "../controls/modelInfo";
import { useStore } from "../store";
import { Button, Panel, Slider, Toggle } from "../ui/ui";

const MODES: { value: SwapOptions["mode"]; label: string }[] = [
  { value: "all", label: "Everyone" },
  { value: "first", label: "First face" },
  { value: "in_order", label: "In order" },
  { value: "selected", label: "Pick each" },
];

const EXPRESSIONS: { value: SwapOptions["expression"]; label: string }[] = [
  { value: "none", label: "None" }, { value: "Happy", label: "Happy" }, { value: "Sad", label: "Sad" },
  { value: "Angry", label: "Angry" }, { value: "Surprised", label: "Surprised" }, { value: "Fear", label: "Fear" },
  { value: "Disgusted", label: "Disgusted" }, { value: "Pain", label: "Pain" }, { value: "Terror", label: "Terror" },
  { value: "Ecstasy", label: "Ecstasy" },
];

const MIXED = "__mixed__";

export function SetupEditor({ targetIds }: { targetIds: string[] }) {
  const targets = useStore((s) => s.targets);
  const setups = useStore((s) => s.setups);
  const shared = useStore((s) => s.shared);
  const trims = useStore((s) => s.trims);
  const sources = useStore((s) => s.sources);
  const catalogue = useStore((s) => s.catalogue);
  const setOwnSetup = useStore((s) => s.setOwnSetup);
  const editClips = useStore((s) => s.editClips);
  const copySetup = useStore((s) => s.copySetup);
  const setTrim = useStore((s) => s.setTrim);
  const selectTarget = useStore((s) => s.selectTarget);
  const setPage = useStore((s) => s.setPage);
  const [copyTo, setCopyTo] = useState("");

  const selectedTargets = useMemo(
    () => targetIds.map((id) => targets.find((target) => target.id === id)).filter((target) => target !== undefined),
    [targetIds, targets],
  );
  const setupValues = selectedTargets.length
    ? selectedTargets.map((target) => setups[target.id] ?? shared).filter((setup) => setup !== null)
    : shared ? [shared] : [];
  const optionValues = setupValues.map((setup) => setup.options);
  const activeSetup = setupValues[0] ?? null;
  const sharedUsers = targets.filter((target) => !setups[target.id]).length;
  const allOwn = selectedTargets.length > 0 && selectedTargets.every((target) => Boolean(setups[target.id]));
  const partlyOwn = selectedTargets.some((target) => Boolean(setups[target.id])) && !allOwn;
  const enhancers = useMemo(() => catalogue ? modelCards("enhancers", catalogue.enhancers) : [], [catalogue]);
  const masks = useMemo(() => catalogue ? modelCards("masks", catalogue.masks) : [], [catalogue]);
  const sourceValue = common(setupValues.map((setup) => setup.sourceId ?? ""));
  const modeValue = common(optionValues.map((options) => options.mode));
  const enhancerValue = common(optionValues.map((options) => options.enhancer));
  const resolutionValue = common(optionValues.map((options) => options.resolution));
  const maskValue = common(optionValues.map((options) => options.mask));
  const expressionValue = common(optionValues.map((options) => options.expression));
  const noFaceValue = common(optionValues.map((options) => options.no_face));
  const imageFormatValue = common(optionValues.map((options) => options.image_format));
  const videoFormatValue = common(optionValues.map((options) => options.video_format));
  const codecValue = common(optionValues.map((options) => options.video_codec));
  const maskTextValue = common(optionValues.map((options) => options.mask_text));
  const enhancerStrengthValue = common(optionValues.map((options) => options.enhancer_blend));
  const expressionStrengthValue = common(optionValues.map((options) => options.expression_strength));
  const qualityValue = common(optionValues.map((options) => options.video_quality));
  const keepAudioValue = common(optionValues.map((options) => options.keep_audio));
  const matchLightValue = common(optionValues.map((options) => options.match_light));
  const steadyVideoValue = common(optionValues.map((options) => options.steady_video));
  const swapStepsValue = common(optionValues.map((options) => options.swap_steps));
  const trimStarts = selectedTargets.map((target) => trims[target.id]?.[0] ?? 0);
  const trimEnds = selectedTargets.map((target) => trims[target.id]?.[1] ?? target.frames);
  const trimStart = common(trimStarts);
  const trimEnd = common(trimEnds);
  const copyChoices = targets.filter((target) => !targetIds.includes(target.id));
  const validCopyTo = copyChoices.some((target) => target.id === copyTo) ? copyTo : "";
  const label = selectedTargets.length === 1 ? `Changing ${selectedTargets[0].name}` : selectedTargets.length ? `Changing ${selectedTargets.length} clips together`
    : `Shared by ${sharedUsers} of ${targets.length} ${targets.length === 1 ? "clip" : "clips"}. Tick clips to change only those.`;

  const updateOptions = (options: Partial<SwapOptions>) => editClips(targetIds, { options });
  const updateSource = (sourceId: string) => editClips(targetIds, { sourceId });
  const updateTrimStart = (value: number) => selectedTargets.forEach((target) => {
    const trim = trims[target.id] ?? [0, target.frames];
    setTrim(target.id, [value, trim[1]]);
  });
  const updateTrimEnd = (value: number) => selectedTargets.forEach((target) => {
    const trim = trims[target.id] ?? [0, target.frames];
    setTrim(target.id, [trim[0], value]);
  });
  const applyOwnMode = (own: boolean) => selectedTargets.forEach((target) => setOwnSetup(target.id, own));
  const openInStudio = () => {
    const target = selectedTargets[0] ?? targets[0];
    if (!target) return;
    selectTarget(target.id);
    setPage("studio");
  };
  const enhancerCopy = enhancers.find((model) => model.id === enhancerValue)?.line;
  const selectedMode = modeValue === "selected";

  return (
    <Panel className="bat-setup-panel">
      <header className="bat-section-head bat-setup-head">
        <div>
          <h2><span aria-hidden>🎛️</span> Settings</h2>
          <p>{label}</p>
        </div>
      </header>
      <div className="bat-setup-body">
        {selectedTargets.length > 0 && (
          <Toggle label="Own settings" emoji="🧩" checked={allOwn} onChange={applyOwnMode}
            hint={partlyOwn ? "Some of these clips have their own settings." : allOwn ? "Turn off to follow the shared settings again." : "Turns on by itself when you change something here."} />
        )}
        <div className="bat-editor-fields">
          <fieldset className="bat-source-field">
            <legend>New face</legend>
            {sourceValue === undefined && <span className="bat-mixed-indicator">Different faces</span>}
            {sources.length ? (
              <div className="bat-source-cards" role="radiogroup" aria-label="Source face">
                {sources.map((source, index) => {
                  const checked = sourceValue === source.id;
                  const focusable = checked || ((sourceValue === "" || sourceValue === undefined) && index === 0);
                  const onSourceKey = (event: KeyboardEvent<HTMLButtonElement>) => {
                    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1
                      : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
                    if (!step && event.key !== "Home" && event.key !== "End") return;
                    event.preventDefault();
                    const nextIndex = event.key === "Home" ? 0
                      : event.key === "End" ? sources.length - 1
                        : (index + step + sources.length) % sources.length;
                    const buttons = event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]');
                    buttons?.[nextIndex]?.focus();
                    updateSource(sources[nextIndex].id);
                  };
                  return (
                    <button key={source.id} type="button" role="radio" aria-checked={checked}
                      tabIndex={focusable ? 0 : -1} onKeyDown={onSourceKey}
                      onClick={() => updateSource(source.id)}>
                      <img src={source.thumb} alt="" />
                      <span>{source.name}</span>
                    </button>
                  );
                })}
              </div>
            ) : <p className="bat-field-note">Add a face in the studio first.</p>}
          </fieldset>

          <SelectField label="Who gets a new face" value={modeValue} mixed={modeValue === undefined}
            options={MODES} onChange={(mode) => updateOptions({ mode })} />
          {selectedMode && (
            <p className="bat-field-note">
              Pick each is chosen in the studio, where you give each person a face.
              <Button look="ghost" emoji="🎛️" onClick={openInStudio}>Choose in studio</Button>
            </p>
          )}

          <div className="bat-control-group">
            <h3>Face detail</h3>
            <SelectField label="Resolution" value={resolutionValue} mixed={resolutionValue === undefined}
              options={RESOLUTIONS.map((item) => ({ value: item.value, label: `${item.label} · ${item.word}` }))}
              onChange={(resolution) => updateOptions({ resolution })} />
            <MixedSlider label="Likeness strength" emoji="🎯" value={swapStepsValue} mixed={swapStepsValue === undefined}
              min={1} max={5} step={1} format={(value) => `${value} of 5`} onChange={(swap_steps) => updateOptions({ swap_steps })} />
          </div>

          <SelectField label="Enhancer" value={enhancerValue} mixed={enhancerValue === undefined}
            options={enhancers.map((model) => ({ value: model.id as SwapOptions["enhancer"], label: model.name }))}
            onChange={(enhancer) => updateOptions({ enhancer })} />
          {enhancerCopy && <p className="bat-field-note">{enhancerCopy}</p>}
          <MixedSlider label="Enhancer strength" emoji="🎚️" value={enhancerStrengthValue} mixed={enhancerStrengthValue === undefined}
            disabled={enhancerValue === "none"} format={(value) => `${Math.round(value * 100)}%`}
            onChange={(enhancer_blend) => updateOptions({ enhancer_blend })} />
          <MixedSlider label="Match the light" emoji="🌗" value={matchLightValue} mixed={matchLightValue === undefined}
            format={(value) => `${Math.round(value * 100)}%`} onChange={(match_light) => updateOptions({ match_light })} />
          <Toggle label="Steady video" emoji="🎥" checked={steadyVideoValue ?? false}
            hint="Less flicker in the face in videos. A little slower. Not visible in the still preview."
            onChange={(steady_video) => updateOptions({ steady_video })} />
          {steadyVideoValue === undefined && <span className="bat-mixed-indicator">Mixed steady video setting</span>}

          <details className="bat-more">
          <summary>🎭 Mask, expression and missing faces</summary>
          <SelectField label="Face mask" value={maskValue} mixed={maskValue === undefined}
            options={masks.map((model) => ({ value: model.id as SwapOptions["mask"], label: model.name }))}
            onChange={(mask) => updateOptions({ mask })} />
          {maskValue === "clip" && (
            <MixedTextField label="What to keep" value={maskTextValue} mixed={maskTextValue === undefined}
              placeholder="cup, hands, hair" onChange={(mask_text) => updateOptions({ mask_text })} />
          )}

          <SelectField label="Expression" value={expressionValue} mixed={expressionValue === undefined}
            options={EXPRESSIONS} onChange={(expression) => {
              if (expression === "none") {
                updateOptions({ expression, expression_strength: 0 });
                return;
              }
              if (targetIds.length) {
                // Clips that change alike are edited together, so that shared ones stay shared.
                const off = targetIds.filter((id) => ((setups[id] ?? shared)?.options.expression_strength ?? 0) === 0);
                const on = targetIds.filter((id) => !off.includes(id));
                if (off.length) editClips(off, { options: { expression, expression_strength: 0.6 } });
                if (on.length) editClips(on, { options: { expression } });
              } else {
                const strength = shared?.options.expression_strength ?? 0;
                updateOptions({ expression, ...(strength === 0 ? { expression_strength: 0.6 } : {}) });
              }
            }} />
          <MixedSlider label="Expression strength" emoji="😊" value={expressionStrengthValue} mixed={expressionStrengthValue === undefined}
            disabled={expressionValue === "none"} format={(value) => `${Math.round(value * 100)}%`}
            onChange={(expression_strength) => updateOptions({ expression_strength })} />

          <SelectField label="When no face is found" value={noFaceValue} mixed={noFaceValue === undefined}
            options={NO_FACE_OPTIONS.map((item) => ({ value: item.value, label: item.label }))}
            onChange={(no_face) => updateOptions({ no_face })} />
          {noFaceValue && <p className="bat-field-note">{NO_FACE_OPTIONS.find((item) => item.value === noFaceValue)?.hint}</p>}

          </details>

          <details className="bat-more">
            <summary>📦 Output</summary>
            <SelectField label="Photo format" value={imageFormatValue} mixed={imageFormatValue === undefined}
              options={[{ value: "png", label: "PNG" }, { value: "jpg", label: "JPG" }, { value: "webp", label: "WebP" }]}
              onChange={(image_format) => updateOptions({ image_format })} />
            <SelectField label="Video format" value={videoFormatValue} mixed={videoFormatValue === undefined}
              options={[{ value: "mp4", label: "MP4" }, { value: "mkv", label: "MKV" }, { value: "webm", label: "WebM" }]}
              onChange={(video_format) => updateOptions({ video_format })} />
            {catalogue && videoFormatValue && (
              <SelectField label="Video encoder" value={codecValue} mixed={codecValue === undefined}
                options={catalogue.codecs[videoFormatValue].map((value) => ({ value, label: CODEC_NAMES[value] }))}
                onChange={(video_codec) => updateOptions({ video_codec })} />
            )}
            {catalogue && videoFormatValue && codecValue && <p className="bat-field-note">{CODEC_LINES[codecValue]}</p>}
            <MixedSlider label="Video quality" emoji="🎚️" value={qualityValue === undefined ? undefined : 51 - qualityValue}
              mixed={qualityValue === undefined} min={0} max={51} step={1} format={(value) => String(value)}
              onChange={(value) => updateOptions({ video_quality: 51 - value })} />
            <Toggle label="Keep the sound in videos" emoji="🔊" checked={keepAudioValue ?? false}
              onChange={(keep_audio) => updateOptions({ keep_audio })} />
            {keepAudioValue === undefined && <span className="bat-mixed-indicator">Mixed sound setting</span>}
          </details>

          <details className="bat-more" open={selectedTargets.length === 1}>
            <summary>✂️ Trim</summary>
            {selectedTargets.length ? (
              <div className="bat-trim-grid">
                <MixedNumberField key={`start:${targetIds.join(",")}`} label="Start frame" value={trimStart} mixed={trimStart === undefined} min={0} max={Math.max(0, ...selectedTargets.map((target) => target.frames - 1))} onChange={updateTrimStart} />
                <MixedNumberField key={`end:${targetIds.join(",")}`} label="End frame (not included)" value={trimEnd} mixed={trimEnd === undefined} min={1} max={Math.max(1, ...selectedTargets.map((target) => target.frames))} onChange={updateTrimEnd} />
              </div>
            ) : <p className="bat-field-note">Tick clips to trim them.</p>}
          </details>

          <div className="bat-copy-row">
            <label className="bat-field">
              <span>Copy these settings to…</span>
              <select value={validCopyTo} onChange={(event) => setCopyTo(event.target.value)} disabled={!activeSetup || !copyChoices.length}>
                <option value="">Choose another clip</option>
                {copyChoices.map((target) => <option key={target.id} value={target.id}>{target.name}</option>)}
              </select>
            </label>
            <Button look="soft" emoji="📋" disabled={!validCopyTo || !selectedTargets.length}
              onClick={() => { copySetup(selectedTargets[0].id, [validCopyTo]); setCopyTo(""); }}>
              Copy settings
            </Button>
          </div>
        </div>
      </div>
    </Panel>
  );
}

function common<T>(values: T[]): T | undefined {
  if (!values.length || values.some((value) => value !== values[0])) return undefined;
  return values[0];
}

function SelectField<T extends string | number>({ label, value, mixed, options, onChange }: {
  label: string; value: T | undefined; mixed: boolean; options: { value: T; label: string }[];
  onChange(value: T): void;
}) {
  const renderedValue = mixed ? MIXED : value === undefined ? "" : String(value);
  return (
    <label className="bat-field">
      <span>{label}</span>
      <select value={renderedValue} onChange={(event) => {
        const selected = options.find((option) => String(option.value) === event.target.value);
        if (selected) onChange(selected.value);
      }}>
        {mixed && <option value={MIXED} disabled>Mixed</option>}
        {options.map((option) => <option key={String(option.value)} value={String(option.value)}>{option.label}</option>)}
      </select>
    </label>
  );
}

function MixedSlider({ label, emoji, value, mixed, min = 0, max = 1, step = 0.01, format, onChange, disabled }: {
  label: string; emoji?: string; value: number | undefined; mixed: boolean; min?: number; max?: number; step?: number;
  format?: (value: number) => string; onChange(value: number): void; disabled?: boolean;
}) {
  const shown = value ?? min;
  return <Slider label={label} emoji={emoji} value={shown} min={min} max={max} step={step}
    format={mixed ? () => "Mixed" : format} onChange={onChange} disabled={disabled} />;
}

export function parseTrimDraft(draft: string | null): number | null {
  if (draft === null || !draft.trim()) return null;
  const parsed = Number(draft);
  return Number.isFinite(parsed) ? parsed : null;
}

/** Keeps what is typed until Enter or leaving the field, so half a number never moves the trim. */
function MixedNumberField({ label, value, mixed, min, max, onChange }: {
  label: string; value: number | undefined; mixed: boolean; min: number; max: number; onChange(value: number): void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    const parsed = parseTrimDraft(draft);
    if (parsed !== null) onChange(parsed);
    setDraft(null);
  };
  return (
    <label className="bat-field">
      <span>{label}</span>
      <input type="number" min={min} max={max} value={draft ?? (mixed ? "" : value ?? "")} placeholder={mixed ? "Mixed" : ""}
        onChange={(event) => setDraft(event.target.value)} onBlur={commit} onKeyDown={(event) => { if (event.key === "Enter") commit(); }} />
    </label>
  );
}

function MixedTextField({ label, value, mixed, placeholder, onChange }: {
  label: string; value: string | undefined; mixed: boolean; placeholder: string; onChange(value: string): void;
}) {
  return (
    <label className="bat-field">
      <span>{label}</span>
      <input type="text" value={mixed ? "" : value ?? ""} placeholder={mixed ? "Mixed" : placeholder} maxLength={300}
        onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}
