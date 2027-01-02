import { useEffect, useMemo, useRef, useState, type ChangeEvent, type CSSProperties } from "react";
import { api, ApiError, captureAnglesProgressText, captureFailureText, FACESET_ANGLE_LIMIT_SECONDS, FACESET_ANGLE_MAX_FRAMES, frameUrl, isAbortError } from "../api/client";
import { frameStart } from "../api/timing";
import type { Catalogue, Faceset, Source, SwapOptions, Target, TargetFace } from "../api/types";
import { CODEC_LINES, CODEC_NAMES, modelCards, NO_FACE_OPTIONS, QUICK_LOOKS, RESOLUTIONS } from "../controls/modelInfo";
import { setNameFrom } from "../facesets/name";
import { create } from "zustand";
import { missingFor, useRunningJob, useStore, useTarget } from "../store";
import { useHdrStore } from "../hdr/store";
import { Button, Segmented, Slider, Toggle } from "../ui/ui";
import { reportUpload } from "./bridge";
import { ConfirmSheet } from "./ConfirmSheet";
import { formatClock } from "./format";
import { Sheet } from "./Sheet";
import { uploadWithProgress, type UploadTask } from "./upload";

const MODES: { value: SwapOptions["mode"]; label: string; emoji: string }[] = [
  { value: "all", label: "All", emoji: "👥" },
  { value: "first", label: "Main", emoji: "1️⃣" },
  { value: "in_order", label: "Order", emoji: "🔢" },
  { value: "selected", label: "Pick", emoji: "🎯" },
];

const EXPRESSIONS: SwapOptions["expression"][] = [
  "none", "Happy", "Sad", "Angry", "Surprised", "Fear", "Disgusted", "Pain", "Terror", "Ecstasy",
];

const pct = (value: number) => `${Math.round(value * 100)}%`;

type UploadState = { kind: "target" | "source"; progress: number; count: number; names: string[]; abort: () => void };

// An upload outlives this tab: looking at another tab must not throw away a half-sent video.
const useUpload = create<{ upload: UploadState | null }>(() => ({ upload: null }));
let activeUpload: UploadTask<unknown> | null = null;
const setUpload = (next: UploadState | null | ((current: UploadState | null) => UploadState | null)) =>
  useUpload.setState((state) => ({ upload: typeof next === "function" ? next(state.upload) : next }));

/** For leaving the computer behind altogether. */
export function cancelUpload() { activeUpload?.abort(); }

export function SwapTab({ onOpenFiles, onOpenQueue }: {
  onOpenFiles: () => void;
  onOpenQueue: () => void;
}) {
  const targets = useStore((s) => s.targets);
  const target = useTarget();
  const sources = useStore((s) => s.sources);
  const sourceId = useStore((s) => s.sourceId);
  const options = useStore((s) => s.options);
  const catalogue = useStore((s) => s.catalogue);
  const presets = useStore((s) => s.presets);
  const frame = useStore((s) => s.frame);
  const trim = useStore((s) => (s.targetId ? s.trims[s.targetId] : undefined));
  const people = useStore((s) => (s.targetId ? s.people[s.targetId] : undefined)) ?? [];
  const peopleFrame = useStore((s) => (s.targetId ? s.peopleFrame[s.targetId] : undefined));
  const assignments = useStore((s) => s.assignments);
  const findingFaces = useStore((s) => s.findingFaces);
  const engine = useStore((s) => s.engine);
  const livePreview = useStore((s) => s.livePreview);
  const preview = useStore((s) => s.preview);
  const running = useRunningJob();

  const selectTarget = useStore((s) => s.selectTarget);
  const removeTarget = useStore((s) => s.removeTarget);
  const acceptTargets = useStore((s) => s.acceptTargets);
  const acceptSources = useStore((s) => s.acceptSources);
  const selectSource = useStore((s) => s.selectSource);
  const removeSource = useStore((s) => s.removeSource);
  const setFrame = useStore((s) => s.setFrame);
  const setTrim = useStore((s) => s.setTrim);
  const findFaces = useStore((s) => s.findFaces);
  const assign = useStore((s) => s.assign);
  const setOption = useStore((s) => s.setOption);
  const setOptions = useStore((s) => s.setOptions);
  const resetOptions = useStore((s) => s.resetOptions);
  const setLivePreview = useStore((s) => s.setLivePreview);
  const refreshPreview = useStore((s) => s.refreshPreview);
  const startJob = useStore((s) => s.startJob);
  const startDraft = useStore((s) => s.startDraft);
  const toast = useStore((s) => s.toast);
  const conversions = useHdrStore((s) => s.conversions);

  const missing = useStore((s) => (s.targetId ? missingFor(s, s.targetId) : "Add a photo or video first"));

  const targetInput = useRef<HTMLInputElement>(null);
  const sourceInput = useRef<HTMLInputElement>(null);

  const upload = useUpload((s) => s.upload);
  const [showOriginal, setShowOriginal] = useState(false);
  // Another clip starts on its own swapped preview, not on the original picked for the last one.
  useEffect(() => { setShowOriginal(false); }, [target?.id]);
  const [moreOpen, setMoreOpen] = useState(false);
  const [facesetOpen, setFacesetOpen] = useState(false);
  const [angleCapture, setAngleCapture] = useState<{ face: TargetFace; number: number } | null>(null);
  const [removeTargetConfirm, setRemoveTargetConfirm] = useState<Target | null>(null);
  const [removeSourceConfirm, setRemoveSourceConfirm] = useState<Source | null>(null);
  const [starting, setStarting] = useState(false);

  const handleUpload = async (kind: "target" | "source", fileList: FileList | null) => {
    const files = fileList ? Array.from(fileList) : [];
    if (!files.length) return;
    if (activeUpload) {
      // A second upload used to cancel the first one without a word.
      toast("An upload is already running. Wait for it, or cancel it first.", "info");
      return;
    }
    const url = kind === "target" ? "/api/targets" : "/api/sources";
    const task = uploadWithProgress<Target[] | Source[]>(url, files, (progress) => {
      setUpload((cur) => (cur ? { ...cur, progress } : null));
    });
    activeUpload = task;
    setUpload({ kind, progress: 0, count: files.length, names: files.map((file) => file.name), abort: task.abort });
    try {
      const added = await task.promise;
      reportUpload(files, true);
      if (kind === "target") {
        const list = added as Target[];
        acceptTargets(list);
        if (list[0]) selectTarget(list[0].id);
        toast(list.length === 1 ? `Added ${list[0].name}` : `Added ${list.length} files`, "success");
      } else {
        const list = added as Source[];
        acceptSources(list);
        toast(list.length === 1 ? `Face ready: ${list[0].name}` : `Added ${list.length} faces`, "success");
      }
    } catch (error) {
      const cancelled = error instanceof DOMException && error.name === "AbortError";
      // A file the computer refuses would be refused again; one you cancelled you did not want sent.
      if (!cancelled && !(error instanceof ApiError && [400, 413, 415, 422].includes(error.status))) reportUpload(files, false);
      if (error instanceof ApiError && error.status === 401) return;
      if (!cancelled) {
        toast(error instanceof Error ? error.message : "Upload failed", "error");
      }
    } finally {
      if (activeUpload === task) {
        activeUpload = null;
        setUpload(null);
      }
    }
  };

  const canSwap = Boolean(target && !missing && engine.state === "ready" && !starting);
  const previewKey = target ? `${target.id}:${frame}` : null;
  const hasFreshPreview = Boolean(preview.url && preview.key === previewKey);
  const showingSwapped = Boolean(!showOriginal && hasFreshPreview && preview.url);
  const baseFrameUrl = target ? frameUrl(target.id, frame, 800) : "";
  const conversion = upload?.kind === "target"
    ? Object.values(conversions).find((item) => upload.names.includes(item.name))
    : undefined;
  const facesAreCurrent = Boolean(target && peopleFrame === frame);

  const hintText = useMemo(() => {
    if (!target) return "Add a photo or video to start";
    if (engine.state !== "ready") return `Engine: ${engine.message || engine.state}`;
    if (missing) return missing;
    if (running) return "Queued right after the running swap";
    if (target.kind === "video" && trim && target.fps > 0) {
      const frames = trim[1] - trim[0];
      return `${((frames / target.fps)).toFixed(1)} s · ${frames} ${frames === 1 ? "frame" : "frames"}`;
    }
    return "Ready to swap";
  }, [target, engine.state, engine.message, missing, running, trim]);

  const onStart = async (draft: boolean) => {
    if (!canSwap) return;
    setStarting(true);
    try {
      const beforeIds = new Set(useStore.getState().jobs.map((job) => job.id));
      if (draft) await startDraft();
      else await startJob("current");
      if (useStore.getState().jobs.some((job) => !beforeIds.has(job.id) && job.state !== "done" && (!draft || job.kind === "draft"))) {
        onOpenQueue();
      }
    } finally {
      setStarting(false);
    }
  };

  const enhancers = useMemo(
    () => (catalogue ? modelCards("enhancers", catalogue.enhancers) : []),
    [catalogue],
  );

  return (
    <div className="ph-tab-content ph-swap">
      <input
        ref={targetInput}
        type="file"
        accept="image/*,video/*"
        multiple
        hidden
        onChange={(e: ChangeEvent<HTMLInputElement>) => {
          void handleUpload("target", e.target.files);
          e.target.value = "";
        }}
      />
      <input
        ref={sourceInput}
        type="file"
        accept="image/*"
        multiple
        hidden
        onChange={(e: ChangeEvent<HTMLInputElement>) => {
          void handleUpload("source", e.target.files);
          e.target.value = "";
        }}
      />

      {upload && (
        <div className="ph-upload-bar" role="status" aria-live="polite">
          <div className="ph-upload-top">
            <span>
              {/* everything is sent: now the computer looks at it, which takes a while when it is busy */}
              {conversion ? (conversion.status === "unavailable" ? conversion.message : conversion.status === "done" ? `Normal-colour copy ready for ${conversion.name}.` : `Turning the HDR colours of ${conversion.name} into normal ones… ${pct(conversion.progress)}`) : upload.progress >= 1 ? (upload.kind === "target" ? "Your computer is opening it…" : "Your computer is looking for the face…") : (
                <>
                  {upload.kind === "target" ? "Uploading media" : "Uploading face"}
                  {upload.count > 1 ? ` (${upload.count})` : ""}… {Math.round(upload.progress * 100)}%
                </>
              )}
            </span>
            <button type="button" className="ph-link-btn" onClick={upload.abort}>Cancel</button>
          </div>
          <div className="ph-progress-track">
            <span style={{ "--p": conversion?.status === "running" ? conversion.progress : upload.progress } as CSSProperties} />
          </div>
        </div>
      )}

      <div className="ph-swap-grid">
        <div className="ph-swap-stage-col">
          {/* Preview Card */}
          <section className="ph-card ph-preview-card" aria-label="Preview">
            {target ? (
              <>
                <div className="ph-preview-frame">
                  <img
                    src={showingSwapped ? preview.url! : baseFrameUrl}
                    alt={showingSwapped ? `Swapped preview of ${target.name}` : `Frame ${frame + 1} of ${target.name}`}
                    className="ph-preview-img"
                  />
                  {preview.loading && (
                    <div className="ph-preview-pill ph-pill-top-left" role="status">
                      <span className="ph-dot-pulse" aria-hidden /> Updating…
                    </div>
                  )}
                  {hasFreshPreview && (
                    <button
                      type="button"
                      className="ph-preview-pill ph-pill-top-right"
                      aria-pressed={showOriginal}
                      onClick={() => setShowOriginal((v) => !v)}
                    >
                      {showOriginal ? "Original" : "Swapped"}
                    </button>
                  )}
                  {preview.seconds !== null && hasFreshPreview && !showOriginal && (
                    <span className="ph-preview-pill ph-pill-bottom-left mono" title={preview.timings
                      ? `Server stages in milliseconds: setup ${preview.timings.setup.toFixed(1)}, decode ${preview.timings.decode.toFixed(1)}, engine ${preview.timings.engine.toFixed(1)}, JPEG ${preview.timings.encode.toFixed(1)}, other ${preview.timings.other.toFixed(1)}`
                      : undefined}>
                      {preview.seconds.toFixed(3)} s
                    </span>
                  )}
                  <span className="ph-preview-pill ph-pill-bottom-right">
                    {target.kind === "video" ? "🎬 Video" : "🖼️ Photo"}
                  </span>
                </div>

                {preview.error && (
                  <p className="ph-inline-error" role="alert">⚠️ {preview.error}</p>
                )}

                <div className="ph-preview-tools">
                  <button
                    type="button"
                    className={`ph-chip${livePreview ? " is-active" : ""}`}
                    aria-pressed={livePreview}
                    onClick={() => setLivePreview(!livePreview)}
                  >
                    <span aria-hidden>{livePreview ? "👁️" : "🙈"}</span> Live preview
                  </button>
                  <button
                    type="button"
                    className="ph-chip"
                    disabled={preview.loading || !target || Boolean(missing) || engine.state !== "ready" || Boolean(running)}
                    title={running ? "Preview pauses while a swap is running" : undefined}
                    onClick={() => void refreshPreview()}
                  >
                    <span aria-hidden>🔄</span> Refresh
                  </button>
                </div>

                {target.kind === "video" && target.frames > 1 && (
                  <div className="ph-scrubber">
                    <div className="ph-scrubber-meta">
                      <span className="mono">{formatClock(frameStart(target, frame))}</span>
                      <span className="mono ph-muted">
                        Frame {frame + 1} / {target.frames}
                      </span>
                      <span className="mono">{formatClock(target.duration)}</span>
                    </div>
                    <input
                      type="range"
                      aria-label="Choose preview frame"
                      min={0}
                      max={Math.max(0, target.frames - 1)}
                      step={1}
                      value={frame}
                      style={{ "--fill": `${(frame / Math.max(1, target.frames - 1)) * 100}%` } as CSSProperties}
                      onChange={(e) => setFrame(Number(e.target.value))}
                    />
                    {trim && (
                      <div className="ph-trim-row">
                        <button type="button" className="ph-chip ph-chip-sm" onClick={() => setTrim(target.id, [frame, Math.max(frame + 1, trim[1])])}>
                          Start here ({trim[0] + 1})
                        </button>
                        <button type="button" className="ph-chip ph-chip-sm" onClick={() => setTrim(target.id, [Math.min(trim[0], frame), frame + 1])}>
                          End here ({trim[1]})
                        </button>
                        {(trim[0] > 0 || trim[1] < target.frames) && (
                          <button type="button" className="ph-chip ph-chip-sm" onClick={() => setTrim(target.id, [0, target.frames])}>
                            Full clip
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </>
            ) : (
              <div className="ph-empty-stage">
                <span className="ph-empty-emoji" aria-hidden>🎬</span>
                <h2>Pick a photo or video</h2>
                <p>Upload from your phone or choose one from your computer’s shared folders.</p>
                <div className="ph-empty-actions">
                  <Button look="solid" emoji="📱" onClick={() => targetInput.current?.click()}>From phone</Button>
                  <Button look="soft" emoji="📁" onClick={onOpenFiles}>From computer</Button>
                </div>
              </div>
            )}
          </section>
        </div>

        <div className="ph-swap-controls-col">
          {/* Target Strip */}
          <section className="ph-card">
            <header className="ph-card-head">
              <h2><span aria-hidden>🎬</span> Photo or video</h2>
              <div className="ph-head-actions">
                <button type="button" className="ph-mini-btn" onClick={() => targetInput.current?.click()}>
                  <span aria-hidden>📱</span> Phone
                </button>
                <button type="button" className="ph-mini-btn" onClick={onOpenFiles}>
                  <span aria-hidden>📁</span> Computer
                </button>
              </div>
            </header>
            {targets.length > 0 ? (
              <div className="ph-strip" role="list" aria-label="Chosen photos and videos">
                {targets.map((item) => {
                  const active = item.id === target?.id;
                  return (
                    <div key={item.id} role="listitem" className={`ph-media-chip${active ? " is-active" : ""}`}>
                      <button type="button" className="ph-media-select" aria-pressed={active} onClick={() => selectTarget(item.id)}>
                        <img src={frameUrl(item.id, 0, 160)} alt="" loading="lazy" />
                        <span className="ph-media-name">{item.name}</span>
                      </button>
                      <button
                        type="button"
                        className="ph-media-remove"
                        aria-label={`Remove ${item.name}`}
                        onClick={() => setRemoveTargetConfirm(item)}
                      >
                        ✕
                      </button>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="ph-muted ph-small-note">Nothing chosen yet.</p>
            )}
          </section>

          {/* Source Face Strip */}
          <section className="ph-card">
            <header className="ph-card-head">
              <h2><span aria-hidden>🙂</span> Source face</h2>
              <div className="ph-head-actions">
                <button type="button" className="ph-mini-btn" onClick={() => sourceInput.current?.click()}>
                  <span aria-hidden>📱</span> Phone
                </button>
                <button type="button" className="ph-mini-btn" onClick={() => setFacesetOpen(true)}>
                  <span aria-hidden>🗂️</span> Sets
                </button>
              </div>
            </header>
            {sources.length > 0 ? (
              <div className="ph-strip" role="list" aria-label="Source faces">
                {sources.map((face) => {
                  const active = face.id === sourceId;
                  return (
                    <div key={face.id} role="listitem" className={`ph-face-chip${active ? " is-active" : ""}`}>
                      <button type="button" className="ph-face-select" aria-pressed={active} onClick={() => selectSource(face.id)}>
                        <img src={face.thumb} alt="" loading="lazy" />
                        <span className="ph-media-name">{face.name}</span>
                      </button>
                      <button
                        type="button"
                        className="ph-media-remove"
                        aria-label={`Remove face ${face.name}`}
                        onClick={() => setRemoveSourceConfirm(face)}
                      >
                        ✕
                      </button>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="ph-muted ph-small-note">Add a photo of a face or pick a saved face set.</p>
            )}
          </section>

          {/* Who Gets Swapped */}
          {options && (
            <section className="ph-card">
              <header className="ph-card-head">
                <h2><span aria-hidden>👥</span> Who gets swapped</h2>
                {target && (
                  <button
                    type="button"
                    className="ph-mini-btn"
                    disabled={findingFaces}
                    onClick={() => void findFaces()}
                  >
                    <span aria-hidden>{findingFaces ? "⏳" : "🔎"}</span> {findingFaces ? "Finding…" : "Find faces"}
                  </button>
                )}
              </header>
              <Segmented
                label="Who gets swapped"
                value={options.mode}
                options={MODES}
                onChange={(mode) => setOption("mode", mode)}
              />
              {options.mode === "selected" && (
                <div className="ph-assign-area">
                  {people.length === 0 ? (
                    <p className="ph-muted ph-small-note">
                      Tap “Find faces” above to pick each person in this frame.
                    </p>
                  ) : (
                    <div className="ph-people-list">
                      {people.map((person, index) => {
                        const chosen = assignments[person.id] ?? null;
                        return (
                          <div key={person.id} className="ph-person-row">
                            <img src={person.thumb} alt={`Person ${index + 1}`} className="ph-person-thumb" />
                            <div className="ph-person-info">
                              <strong>Person {index + 1}</strong>
                              <div className="ph-person-choices">
                                <button
                                  type="button"
                                  className={`ph-chip ph-chip-sm${chosen === null ? " is-active" : ""}`}
                                  aria-pressed={chosen === null}
                                  onClick={() => assign(person.id, null)}
                                >
                                  Keep
                                </button>
                                {sources.map((face) => (
                                  <button
                                    key={face.id}
                                    type="button"
                                    className={`ph-chip ph-chip-sm${chosen === face.id ? " is-active" : ""}`}
                                    aria-pressed={chosen === face.id}
                                    onClick={() => assign(person.id, face.id)}
                                  >
                                    <img src={face.thumb} alt="" className="ph-chip-face" />
                                    <span>{face.name}</span>
                                  </button>
                                ))}
                              </div>
                              {target?.kind === "video" && (
                                <div className="ph-angle-actions">
                                  <Button look="soft" emoji="📐" className="ph-angle-trigger"
                                    disabled={!facesAreCurrent}
                                    title={facesAreCurrent ? "Capture this person's clearest views across the video" : "Find faces again at the current frame first"}
                                    onClick={() => setAngleCapture({ face: person, number: index + 1 })}>
                                    Capture face angles
                                  </Button>
                                  {!facesAreCurrent && <small>Find faces again at the current frame to capture this person.</small>}
                                </div>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </section>
          )}

          {/* Main Settings */}
          {options && catalogue && (
            <section className="ph-card ph-settings-card">
              <header className="ph-card-head">
                <h2><span aria-hidden>🎛️</span> Look & quality</h2>
                <button type="button" className="ph-mini-btn" onClick={() => setMoreOpen(true)}>
                  <span aria-hidden>⋯</span> More
                </button>
              </header>

              {/* Presets + quick looks */}
              <div className="ph-strip ph-preset-strip" aria-label="Presets">
                {QUICK_LOOKS.map((look) => (
                  <button
                    key={look.id}
                    type="button"
                    className={`ph-chip${look.matches(options) ? " is-active" : ""}`}
                    onClick={() => setOptions(look.patch)}
                  >
                    <span aria-hidden>{look.emoji}</span> {look.label}
                  </button>
                ))}
                {presets.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    className="ph-chip"
                    onClick={() => {
                      setOptions(preset.options);
                      toast(`Preset: ${preset.name}`, "info");
                    }}
                  >
                    <span aria-hidden>{preset.emoji || "✨"}</span> {preset.name}
                  </button>
                ))}
              </div>
              <p className="ph-setting-note">{QUICK_LOOKS.find((look) => look.matches(options))?.description ?? "Quick Looks apply a bundle of model, detail, and pass settings."}</p>

              <div className="ph-control-group">
                <label className="ph-sublabel" htmlFor="ph-enhancer">Enhancer</label>
                <div className="ph-select-wrap">
                  <select
                    id="ph-enhancer"
                    className="ph-select"
                    value={options.enhancer}
                    onChange={(e) => setOption("enhancer", e.target.value as SwapOptions["enhancer"])}
                  >
                    {enhancers.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.emoji} {m.name}{m.installed ? "" : ` (downloads ${m.download_mb} MB)`}
                      </option>
                    ))}
                  </select>
                </div>
                <p className="ph-setting-note">{enhancers.find((model) => model.id === options.enhancer)?.line ?? "Enhancement can add or change face detail."}</p>
              </div>

              {options.enhancer !== "none" && (
                <div className="ph-control-group">
                  <Slider
                    label="Enhancement strength"
                    emoji="🎚️"
                    value={options.enhancer_blend}
                    min={0}
                    max={1}
                    step={0.01}
                    format={pct}
                    onChange={(v) => setOption("enhancer_blend", v)}
                  />
                  <p className="ph-setting-note">Lower values keep more of the raw swap. Stronger restoration can alter texture or facial detail.</p>
                </div>
              )}

              <div className="ph-control-group">
                <span className="ph-sublabel">Detail size</span>
                <Segmented
                  label="Detail size"
                  value={options.resolution}
                  options={RESOLUTIONS.map((r) => ({ value: r.value, label: `${r.label} · ${r.word}` }))}
                  onChange={(v) => setOption("resolution", v)}
                />
                <p className="ph-setting-note">{RESOLUTIONS.find((item) => item.value === options.resolution)?.hint}</p>
              </div>

              <div className="ph-control-group">
                <Slider
                  label="Likeness strength"
                  emoji="🎯"
                  value={options.swap_steps}
                  min={1}
                  max={5}
                  step={1}
                  format={(v) => `${v} of 5`}
                  onChange={(v) => setOption("swap_steps", v)}
                />
                <p className="ph-setting-note">Each step repeats the swap pass and takes more processing. More steps do not guarantee a closer match.</p>
              </div>

              <div className="ph-control-group">
                <Slider
                  label="Match the light"
                  emoji="🌗"
                  value={options.match_light}
                  min={0}
                  max={1}
                  step={0.01}
                  format={pct}
                  onChange={(v) => setOption("match_light", v)}
                />
                <p className="ph-setting-note">Matches the new face's lighting and skin tone to the scene. It also works on black-and-white footage.</p>
              </div>

              <Toggle
                label="Steady video"
                emoji="🎥"
                checked={options.steady_video}
                onChange={(v) => setOption("steady_video", v)}
              />
              <p className="ph-setting-note">Smooths face changes across video frames. It is not used for still previews and adds video-processing work.</p>

              <Button look="soft" emoji="⚙️" className="ph-wide-btn" onClick={() => setMoreOpen(true)}>
                More settings
              </Button>
            </section>
          )}
        </div>
      </div>

      {/* Action Bar */}
      <div className="ph-swap-cta">
        <p className={`ph-cta-hint${canSwap ? " is-ready" : ""}`} role="status">
          <span aria-hidden>{canSwap ? "✨" : "💡"}</span> {hintText}
        </p>
        <div className="ph-cta-row">
          {target?.kind === "video" && (
            <Button
              look="soft"
              emoji="⚡"
              className="ph-cta-draft"
              disabled={!canSwap}
              onClick={() => void onStart(true)}
            >
              Quick draft
            </Button>
          )}
          <Button
            look="solid"
            emoji="🚀"
            className="ph-cta-swap"
            disabled={!canSwap}
            onClick={() => void onStart(false)}
          >
            {starting ? "Starting…" : running ? "Queue swap" : "Swap"}
          </Button>
        </div>
      </div>

      {/* Face sets picker sheet */}
      <FacesetSheet
        open={facesetOpen}
        onClose={() => setFacesetOpen(false)}
        onPick={async (id) => {
          await useStore.getState().useFaceset(id);
          setFacesetOpen(false);
        }}
      />

      <CaptureAnglesSheet
        open={angleCapture !== null}
        targetId={target?.id ?? null}
        targetName={target?.name ?? "Video"}
        face={angleCapture?.face ?? null}
        personNumber={angleCapture?.number ?? 1}
        onClose={() => setAngleCapture(null)}
      />

      {/* More settings sheet */}
      {options && catalogue && (
        <MoreSettingsSheet
          open={moreOpen}
          options={options}
          catalogue={catalogue}
          onClose={() => setMoreOpen(false)}
          onReset={() => { resetOptions(); toast("Settings reset to defaults", "info"); }}
        />
      )}

      <ConfirmSheet
        open={Boolean(removeTargetConfirm)}
        title="Remove this file?"
        body={removeTargetConfirm ? `Remove “${removeTargetConfirm.name}” from your current list?` : ""}
        confirmLabel="Remove"
        confirmEmoji="🗑️"
        danger
        onConfirm={() => { if (removeTargetConfirm) void removeTarget(removeTargetConfirm.id); }}
        onClose={() => setRemoveTargetConfirm(null)}
      />

      <ConfirmSheet
        open={Boolean(removeSourceConfirm)}
        title="Remove this face?"
        body={removeSourceConfirm ? `Remove “${removeSourceConfirm.name}” from your source faces?` : ""}
        confirmLabel="Remove"
        confirmEmoji="🗑️"
        danger
        onConfirm={() => { if (removeSourceConfirm) void removeSource(removeSourceConfirm.id); }}
        onClose={() => setRemoveSourceConfirm(null)}
      />
    </div>
  );
}

function FacesetSheet({ open, onClose, onPick }: {
  open: boolean;
  onClose: () => void;
  onPick: (id: string) => Promise<void>;
}) {
  const facesets = useStore((s) => s.facesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const [busyId, setBusyId] = useState<string | null>(null);

  useEffect(() => {
    if (open && facesets === null) void loadFacesets();
  }, [open, facesets, loadFacesets]);

  return (
    <Sheet open={open} onClose={onClose} title="Face sets" emoji="🗂️">
      {facesets === null ? (
        <p className="ph-muted ph-center-pad">Loading face sets…</p>
      ) : facesets.length === 0 ? (
        <div className="ph-empty-inline">
          <span aria-hidden>🗂️</span>
          <p>No saved face sets yet. Create them on your computer to reuse faces anytime.</p>
        </div>
      ) : (
        <div className="ph-faceset-grid">
          {facesets.map((set: Faceset) => (
            <button
              key={set.id}
              type="button"
              className="ph-faceset-card"
              disabled={busyId !== null}
              onClick={async () => {
                setBusyId(set.id);
                try {
                  await onPick(set.id);
                } finally {
                  setBusyId(null);
                }
              }}
            >
              {set.pictures[0] ? (
                <img src={set.pictures[0].url} alt="" loading="lazy" />
              ) : (
                <span className="ph-faceset-blank" aria-hidden>🙂</span>
              )}
              <strong>{set.name}</strong>
              <small>{set.pictures.length} {set.pictures.length === 1 ? "photo" : "photos"}</small>
            </button>
          ))}
        </div>
      )}
    </Sheet>
  );
}

function CaptureAnglesSheet({ open, targetId, targetName, face, personNumber, onClose }: {
  open: boolean;
  targetId: string | null;
  targetName: string;
  face: TargetFace | null;
  personNumber: number;
  onClose: () => void;
}) {
  const facesets = useStore((s) => s.facesets);
  const loadFacesets = useStore((s) => s.loadFacesets);
  const [destinationId, setDestinationId] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; error?: boolean } | null>(null);
  /** The angle scan that is running, if any. Closing the sheet or leaving the page stops it. */
  const scan = useRef<AbortController | null>(null);
  useEffect(() => () => scan.current?.abort(), []);
  useEffect(() => { if (!open) scan.current?.abort(); }, [open]);

  useEffect(() => {
    if (!open) return;
    setDestinationId("");
    setName(setNameFrom(`${targetName} · Person ${personNumber}`));
    setNote(null);
  }, [open, targetName, personNumber]);

  useEffect(() => {
    if (open && facesets === null) void loadFacesets();
  }, [open, facesets, loadFacesets]);

  const cancelScan = () => scan.current?.abort();
  const closeSheet = () => {
    scan.current?.abort();
    onClose();
  };

  const capture = async (createNew: boolean) => {
    if (!targetId || !face || busy) return;
    const controller = new AbortController();
    scan.current = controller;
    setBusy(true);
    setNote({ text: `Scanning up to ${FACESET_ANGLE_MAX_FRAMES} spaced frames. This can take up to ${FACESET_ANGLE_LIMIT_SECONDS} seconds…` });
    let createdId: string | null = null;
    try {
      let setId = destinationId;
      let setName = facesets?.find((set) => set.id === setId)?.name ?? "";
      if (createNew) {
        if (!name.trim()) throw new Error("Enter a name for the new face set.");
        const created = await api.addFaceset(name.trim());
        setId = created.id;
        createdId = created.id;
        setName = created.name;
      }
      if (!setId) throw new Error("Choose a face set first.");

      const result = await api.captureFacesetAngles(setId, targetId, face.id, (job) => {
        if (scan.current === controller) setNote({ text: captureAnglesProgressText(job) });
      }, controller.signal);
      // Closed or cancelled just as the answer came in: the set is not selected, assigned or refreshed.
      if (controller.signal.aborted || scan.current !== controller) return;
      await loadFacesets();
      if (controller.signal.aborted || scan.current !== controller) return;
      await useStore.getState().useFaceset(setId);
      if (controller.signal.aborted || scan.current !== controller) return;
      const updated = useStore.getState().sources.find((source) => source.faceset_id === setId);
      if (updated) useStore.getState().assign(face.id, updated.id);
      if (scan.current !== controller) return;

      const views = result.views.length ? result.views.join(", ") : "none";
      const missing = result.missing.length ? ` Missing: ${result.missing.join(", ")}.` : " All five view groups were found.";
      const limit = result.timed_out ? ` Scan reached the ${FACESET_ANGLE_LIMIT_SECONDS}-second limit.` : "";
      const selection = updated
        ? ` The face set is selected and assigned to Person ${personNumber}.`
        : " Saved angles to the face set, but could not select it automatically.";
      setNote({ text: `Scanned ${result.scanned} frames and added ${result.added} views (${views}) to ${setName}.${selection}${missing}${limit}` });
    } catch (error) {
      const cancelled = isAbortError(error) || controller.signal.aborted;
      if (createdId) {
        try { await api.deleteFaceset(createdId); } catch { /* Keep the scan error visible. */ }
      }
      if (!cancelled || createdId) await loadFacesets();
      if (scan.current === controller) {
        setNote(cancelled ? { text: "Scan cancelled." } : { text: captureFailureText(error), error: true });
      }
    } finally {
      if (scan.current === controller) {
        scan.current = null;
        setBusy(false);
      }
    }
  };

  return (
    <Sheet open={open} onClose={closeSheet} title={`Capture angles · Person ${personNumber}`} emoji="📐">
      <div className="ph-angle-sheet">
        <p className="ph-muted">Recast scans up to {FACESET_ANGLE_MAX_FRAMES} spaced frames and saves the clearest frontal, left, right, up, and down views it finds. It can only capture angles that appear in the video, and stops after {FACESET_ANGLE_LIMIT_SECONDS} seconds.</p>
        <label className="ph-field">New face set name
          <input className="ph-input" value={name} maxLength={60} onChange={(event) => setName(event.target.value)} />
        </label>
        <Button look="solid" emoji={busy ? "⏳" : "✨"} disabled={busy || !name.trim()} onClick={() => void capture(true)}>
          {busy ? "Capturing…" : "Create set and capture"}
        </Button>
        {facesets === null ? (
          <p className="ph-muted">Loading saved face sets…</p>
        ) : facesets.length === 0 ? (
          <p className="ph-muted ph-small-note">No saved sets yet. Create a new one to capture these angles.</p>
        ) : (
          <>
            <label className="ph-field">Or add to a saved set
              <select className="ph-select" value={destinationId} onChange={(event) => setDestinationId(event.target.value)}>
                <option value="">Choose a face set</option>
                {facesets.map((set: Faceset) => <option key={set.id} value={set.id}>{set.name}</option>)}
              </select>
            </label>
            <Button disabled={busy || !destinationId} onClick={() => void capture(false)}>
              {busy ? "Capturing…" : "Capture into selected set"}
            </Button>
          </>
        )}
        {busy && <Button look="soft" emoji="⏹️" onClick={cancelScan}>Cancel scan</Button>}
        {note && <p className={`ph-angle-note${note.error ? " is-error" : ""}`} role="status">{note.text}</p>}
      </div>
    </Sheet>
  );
}

function MoreSettingsSheet({ open, options, catalogue, onClose, onReset }: {
  open: boolean;
  options: SwapOptions;
  catalogue: Catalogue;
  onClose: () => void;
  onReset: () => void;
}) {
  const setOption = useStore((s) => s.setOption);
  const swappers = useMemo(() => modelCards("swappers", catalogue.swappers), [catalogue]);
  const masks = useMemo(() => modelCards("masks", catalogue.masks), [catalogue]);
  const codecs = catalogue.codecs[options.video_format] ?? [];

  return (
    <Sheet open={open} onClose={onClose} title="More settings" emoji="⚙️">
      <div className="ph-more-stack">
        <div className="ph-control-group">
          <label className="ph-sublabel" htmlFor="ph-swapper">Face swapper</label>
          <select
            id="ph-swapper"
            className="ph-select"
            value={options.swapper}
            onChange={(e) => setOption("swapper", e.target.value as SwapOptions["swapper"])}
          >
            {swappers.map((m) => (
              <option key={m.id} value={m.id}>
                {m.emoji} {m.name}{m.installed ? "" : ` (downloads ${m.download_mb} MB)`}
              </option>
            ))}
          </select>
          <p className="ph-setting-note">{swappers.find((model) => model.id === options.swapper)?.line || "Details are not available for this model."}</p>
        </div>

        <Slider
          label="Face certainty"
          emoji="🔍"
          value={options.detection_threshold}
          min={0.3}
          max={0.8}
          step={0.05}
          format={pct}
          onChange={(v) => setOption("detection_threshold", v)}
        />
        <p className="ph-setting-note">Higher asks for more confidence and can miss real faces. Lower can accept false detections.</p>

        <Slider
          label="Recognise chosen person"
          emoji="🎯"
          value={options.max_face_distance}
          min={0.01}
          max={1}
          step={0.01}
          format={(v) => v.toFixed(2)}
          onChange={(v) => setOption("max_face_distance", v)}
        />
        <p className="ph-setting-note">Only used when choosing a person. Higher accepts less similar faces and can match the wrong person; lower can reject more frames.</p>

        <div className="ph-toggle-stack">
          <Toggle label="Look for sideways faces" emoji="🔄" checked={options.auto_rotate} onChange={(v) => setOption("auto_rotate", v)} />
          <Toggle label="Match the head angle" emoji="🧊" checked={options.match_pose} onChange={(v) => setOption("match_pose", v)} />
          <Toggle label="Best pose from face set" emoji="🎞️" checked={options.source_bank} onChange={(v) => setOption("source_bank", v)} />
        </div>
        <p className="ph-setting-note">Rotated detection and pose matching add processing. Best pose needs a face set with useful angle variation; it cannot create views that are missing.</p>

        <div className="ph-control-group">
          <label className="ph-sublabel" htmlFor="ph-noface">When no face is found</label>
          <select
            id="ph-noface"
            className="ph-select"
            value={options.no_face}
            onChange={(e) => setOption("no_face", e.target.value as SwapOptions["no_face"])}
          >
            {NO_FACE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          <p className="ph-setting-note">{NO_FACE_OPTIONS.find((item) => item.value === options.no_face)?.hint}</p>
        </div>

        <hr className="ph-divider" />

        <div className="ph-control-group">
          <label className="ph-sublabel" htmlFor="ph-mask">Mask</label>
          <select
            id="ph-mask"
            className="ph-select"
            value={options.mask}
            onChange={(e) => setOption("mask", e.target.value as SwapOptions["mask"])}
          >
            {masks.map((m) => (
              <option key={m.id} value={m.id}>
                {m.emoji} {m.name}{m.installed ? "" : ` (downloads ${m.download_mb} MB)`}
              </option>
            ))}
          </select>
          <p className="ph-setting-note">{masks.find((model) => model.id === options.mask)?.line || "Details are not available for this mask."}</p>
        </div>

        {options.mask === "clip" && (
          <div className="ph-field">
            <label htmlFor="ph-mask-text">What to keep untouched</label>
            <input
              id="ph-mask-text"
              type="text"
              className="ph-input"
              value={options.mask_text}
              maxLength={300}
              placeholder="glasses, hands, hair"
              onChange={(e) => setOption("mask_text", e.target.value)}
            />
            <p className="ph-setting-note">List objects that should remain from the original, separated by commas. The mask can miss or over-select them.</p>
          </div>
        )}

        <Toggle label="Restore original mouth" emoji="👄" checked={options.restore_mouth} onChange={(v) => setOption("restore_mouth", v)} />
        <p className="ph-setting-note">Keeps the target's mouth over the swap. The edge may not align well in every frame.</p>

        <div className="ph-control-group">
          <label className="ph-sublabel" htmlFor="ph-expression">Expression</label>
          <select
            id="ph-expression"
            className="ph-select"
            value={options.expression}
            onChange={(e) => setOption("expression", e.target.value as SwapOptions["expression"])}
          >
            {EXPRESSIONS.map((exp) => <option key={exp} value={exp}>{exp === "none" ? "Keep original" : exp}</option>)}
          </select>
          <p className="ph-setting-note">Expression changes can look less natural when the source pose or mouth shape differs. Use the strength control gently.</p>
        </div>

        {options.expression !== "none" && (
          <Slider
            label="Expression strength"
            emoji="😊"
            value={options.expression_strength}
            min={0}
            max={1}
            step={0.05}
            format={pct}
            onChange={(v) => setOption("expression_strength", v)}
          />
        )}

        <hr className="ph-divider" />

        <div className="ph-control-group">
          <span className="ph-sublabel">Photo format</span>
          <Segmented
            label="Photo format"
            value={options.image_format}
            options={[
              { value: "png", label: "PNG" },
              { value: "jpg", label: "JPG" },
              { value: "webp", label: "WebP" },
            ]}
            onChange={(v) => setOption("image_format", v)}
          />
          <p className="ph-setting-note">PNG keeps image pixels losslessly but is usually larger. JPG is lossy; WebP can be lossy or lossless, and support depends on the app.</p>
        </div>

        <div className="ph-control-group">
          <span className="ph-sublabel">Video format</span>
          <Segmented
            label="Video format"
            value={options.video_format}
            options={[
              { value: "mp4", label: "MP4" },
              { value: "mkv", label: "MKV" },
              { value: "webm", label: "WebM" },
            ]}
            onChange={(v) => setOption("video_format", v)}
          />
          <p className="ph-setting-note">The container affects which video and audio codecs can be used and how widely the result plays.</p>
        </div>

        {codecs.length > 0 && (
          <div className="ph-control-group">
            <label className="ph-sublabel" htmlFor="ph-codec">Video encoder</label>
            <select
              id="ph-codec"
              className="ph-select"
              value={options.video_codec}
              onChange={(e) => setOption("video_codec", e.target.value as SwapOptions["video_codec"])}
            >
              {codecs.map((c) => <option key={c} value={c}>{CODEC_NAMES[c]}</option>)}
            </select>
            <p className="ph-setting-note">{CODEC_LINES[options.video_codec]}</p>
          </div>
        )}

        <Slider
          label="Video quality"
          emoji="🎞️"
          value={51 - options.video_quality}
          min={0}
          max={51}
          step={1}
          format={(v) => `${v} / 51`}
          onChange={(v) => setOption("video_quality", 51 - v)}
        />
        <p className="ph-setting-note">Moving right keeps more encoded detail and usually makes a larger file. The final size depends on the clip and encoder.</p>

        <Toggle label="Keep the sound" emoji="🔊" checked={options.keep_audio} onChange={(v) => setOption("keep_audio", v)} />
        <p className="ph-setting-note">Keeps the original audio track when the chosen output supports it.</p>

        <Button look="ghost" emoji="↩️" className="ph-wide-btn" onClick={onReset}>
          Reset all settings
        </Button>
      </div>
    </Sheet>
  );
}
