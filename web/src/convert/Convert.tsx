import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { api, fileUrl, frameUrl, resultFrameUrl, resultUrl } from "../api/client";
import type { ConvertCapabilities, ConvertEstimate, ConvertGoal, ConvertJob, ConvertPreset, ConvertProfileId } from "../api/types";
import { ConverterProfileDetails } from "./ConverterProfileDetails";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { Icon } from "../ui/Icons";
import { Button, Panel, Toggle } from "../ui/ui";
import { converterProfileById, detectConverterProfile, formatConvertRatio, formatDuration, GOALS, isVideoFileName, makeConvertRequest, PRESETS, stageLabel, validTargetMb, CONVERT_PROFILES, type ConvertSourceRef } from "./helpers";
import "./convert.css";

type SourceRef = ConvertSourceRef;

export function Convert() {
  const results = useStore((state) => state.results);
  const targets = useStore((state) => state.targets);
  const converts = useStore((state) => state.converts);
  const convertSource = useStore((state) => state.convertSource);
  const uploadTargets = useStore((state) => state.uploadTargets);
  const uploading = useStore((state) => state.uploading);
  const startConvert = useStore((state) => state.startConvert);
  const cancelConvert = useStore((state) => state.cancelConvert);
  const forgetConvert = useStore((state) => state.forgetConvert);
  const toast = useStore((state) => state.toast);
  const settings = useStore((state) => state.settings);
  const view = useStore((state) => state.view);
  const setPage = useStore((state) => state.setPage);
  const [selected, setSelected] = useState<SourceRef | null>(null);
  const [listTab, setListTab] = useState<"results" | "targets">("results");
  const savedProfileId = settings?.converter_profile ?? "a";
  const [preset, setPreset] = useState<ConvertPreset>(() => converterProfileById(savedProfileId).settings.preset);
  const [goal, setGoal] = useState<ConvertGoal>(() => converterProfileById(savedProfileId).settings.goal);
  const [targetMb, setTargetMb] = useState("200");
  const [maxShrink, setMaxShrink] = useState(() => converterProfileById(savedProfileId).settings.maxShrink);
  const [smoothGradients, setSmoothGradients] = useState(() => converterProfileById(savedProfileId).settings.smoothGradients);
  const [openProfileId, setOpenProfileId] = useState<ConvertProfileId | null>(null);
  const [estimate, setEstimate] = useState<ConvertEstimate | null>(null);
  const [estimateError, setEstimateError] = useState<string | null>(null);
  const [estimateLoading, setEstimateLoading] = useState(false);
  const [capabilities, setCapabilities] = useState<ConvertCapabilities | null>(null);
  const [dragging, setDragging] = useState(false);
  const [targetSizes, setTargetSizes] = useState<Record<string, number | null>>({});
  const [submitting, setSubmitting] = useState(false);
  const fetchedTargetIds = useRef(new Set<string>());
  const userEditedProfile = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (userEditedProfile.current) return;
    const profile = converterProfileById(savedProfileId);
    setPreset(profile.settings.preset);
    setGoal(profile.settings.goal);
    setMaxShrink(profile.settings.maxShrink);
    setSmoothGradients(profile.settings.smoothGradients);
  }, [savedProfileId]);

  const applyProfile = (id: ConvertProfileId) => {
    userEditedProfile.current = true;
    const profile = converterProfileById(id);
    setPreset(profile.settings.preset);
    setGoal(profile.settings.goal);
    setMaxShrink(profile.settings.maxShrink);
    setSmoothGradients(profile.settings.smoothGradients);
  };

  const videoResults = useMemo(() => [...results].filter((item) => item.kind === "video").sort((a, b) => b.created - a.created), [results]);
  const videoTargets = useMemo(() => targets.filter((item) => item.kind === "video").slice().reverse(), [targets]);
  const selectedResult = selected?.kind === "result" ? videoResults.find((item) => item.name === selected.id) ?? null : null;
  const selectedTarget = selected?.kind === "target" ? videoTargets.find((item) => item.id === selected.id) ?? null : null;
  const selectedName = selectedResult?.name ?? selectedTarget?.name ?? "";

  useEffect(() => {
    const exists = (source: SourceRef) => source.kind === "result"
      ? videoResults.some((item) => item.name === source.id)
      : videoTargets.some((item) => item.id === source.id);
    if (convertSource) {
      if (exists(convertSource)) {
        setSelected(convertSource);
        setListTab(convertSource.kind === "target" ? "targets" : "results");
        useStore.setState({ convertSource: null });
        return;
      }
      // Results may still be refreshing right after a job finishes; wait briefly before discarding.
      const timer = window.setTimeout(() => {
        if (useStore.getState().convertSource === convertSource) {
          useStore.setState({ convertSource: null });
        }
      }, 2000);
      return () => window.clearTimeout(timer);
    }
    if (selected && exists(selected)) return;
    const next: SourceRef | null = videoResults[0]
      ? { kind: "result", id: videoResults[0].name }
      : videoTargets[0] ? { kind: "target", id: videoTargets[0].id } : null;
    setSelected(next);
    if (next) setListTab(next.kind === "target" ? "targets" : "results");
  }, [convertSource, selected, videoResults, videoTargets]);

  useEffect(() => {
    api.convertCapabilities().then(setCapabilities).catch(() => setCapabilities(null));
  }, []);

  useEffect(() => {
    for (const target of videoTargets) {
      if (fetchedTargetIds.current.has(target.id)) continue;
      fetchedTargetIds.current.add(target.id);
      fetch(fileUrl(target.id), { method: "HEAD" }).then((response) => {
        if (!response.ok) {
          setTargetSizes((before) => ({ ...before, [target.id]: null }));
          return;
        }
        const size = Number(response.headers.get("content-length"));
        setTargetSizes((before) => ({ ...before, [target.id]: Number.isFinite(size) && size > 0 ? size : null }));
      }).catch(() => {
        setTargetSizes((before) => ({ ...before, [target.id]: null }));
      });
    }
  }, [videoTargets]);

  const targetSizeInvalid = goal === "target_size" && validTargetMb(targetMb) === null;
  const request = useMemo(() => selected && !targetSizeInvalid ? makeConvertRequest(selected, preset, goal, targetMb, maxShrink, smoothGradients) : null,
    [selected, targetSizeInvalid, preset, goal, targetMb, maxShrink, smoothGradients]);
  const moveInGroup = (event: KeyboardEvent<HTMLButtonElement>, selector: string) => {
    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    const jump = event.key === "Home" ? 0 : event.key === "End" ? -1 : null;
    if (!step && jump === null) return;
    const group = event.currentTarget.closest("[role=tablist], [role=radiogroup]");
    if (!group) return;
    const items = Array.from(group.querySelectorAll<HTMLButtonElement>(selector));
    const current = items.indexOf(event.currentTarget);
    if (current < 0 || items.length < 2) return;
    event.preventDefault();
    const next = jump === 0 ? 0 : jump === -1 ? items.length - 1 : (current + step + items.length) % items.length;
    items[next].focus();
    items[next].click();
  };
  // The figures of another video must not stay up while this one is worked out; a changed setting keeps them.
  useEffect(() => { setEstimate(null); }, [selected?.kind, selected?.id]);
  useEffect(() => {
    if (!request) {
      setEstimate(null);
      setEstimateError(null);
      setEstimateLoading(false);
      return;
    }
    let current = true;
    const controller = new AbortController();
    setEstimateLoading(true);
    setEstimateError(null);
    const timer = window.setTimeout(() => {
      api.convertEstimate(request, controller.signal).then((value) => {
        if (current) setEstimate(value);
      }).catch((error) => {
        if (current && !(error instanceof Error && error.name === "AbortError")) {
          setEstimate(null);
          setEstimateError(error instanceof Error ? error.message : "Could not estimate this conversion.");
        }
      }).finally(() => { if (current) setEstimateLoading(false); });
    }, 300);
    return () => { current = false; window.clearTimeout(timer); controller.abort(); };
  }, [request]);

  const addFiles = async (files: FileList | File[]) => {
    if (uploading === "targets") return;
    const videos = Array.from(files).filter((file) => isVideoFileName(file.name));
    if (!videos.length) {
      toast("Only videos can be compressed.");
      return;
    }
    const added = await uploadTargets(videos);
    const firstVideo = added.find((item) => item.kind === "video");
    if (firstVideo) {
      setListTab("targets");
      setSelected({ kind: "target", id: firstVideo.id });
    }
  };
  const activeHardware = capabilities && (capabilities.nvenc_av1 || capabilities.nvenc_hevc || capabilities.nvenc_h264);
  const runningJobs = converts.filter((job) => job.state === "queued" || job.state === "running").sort((a, b) => b.created - a.created);
  const history = converts.slice().sort((a, b) => b.created - a.created);

  const submit = async () => {
    if (!request || submitting) return;
    setSubmitting(true);
    try { await startConvert(request); } finally { setSubmitting(false); }
  };

  return (
    <Panel className="cvt-panel">
      <div className="cvt-scroll">
        <header className="cvt-header">
          <div className="cvt-title-block">
            <Icon name="convert" size={24} />
            <div>
              <h1>Convert</h1>
              <p>Shrink large videos for phones, tablets, TVs, and projectors without losing sharpness.</p>
            </div>
          </div>
          {activeHardware && <span className="cvt-hardware">{capabilities.gpu_name ? `${capabilities.gpu_name} hardware encoder ready` : "Hardware encoder ready"}</span>}
        </header>

        <div className="cvt-columns">
          <div className="cvt-left">
            <section className="cvt-section cvt-picker" aria-labelledby="cvt-pick-heading">
              <div className="cvt-section-head">
                <div><h2 id="cvt-pick-heading">Choose a video</h2><p>Pick a finished video or add one from this PC.</p></div>
              </div>
              <div className={`cvt-drop${dragging ? " is-over" : ""}`} data-over={dragging}
                onDragOver={(event) => {
                  if (!event.dataTransfer.types.includes("Files")) return;
                  event.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }}
                onDrop={(event) => {
                  if (!event.dataTransfer.types.includes("Files")) return;
                  event.preventDefault();
                  setDragging(false);
                  void addFiles(event.dataTransfer.files);
                }}>
                <span aria-hidden>＋</span>
                <div><strong>Add a video from this PC</strong><small>{uploading === "targets" ? "Uploading video…" : "Choose a video file to upload it to Recast."}</small></div>
                <Button look="soft" disabled={uploading === "targets"} onClick={() => inputRef.current?.click()}>{uploading === "targets" ? "Uploading…" : "Choose video"}</Button>
                <input ref={inputRef} className="cvt-file-input" type="file" accept=".mp4,.mkv,.mov,.webm,.avi,.gif" multiple
                  aria-label="Choose video files to upload" onChange={(event) => { if (event.target.files?.length) void addFiles(event.target.files); event.currentTarget.value = ""; }} />
              </div>
              <div className="cvt-list-tabs" role="tablist" aria-label="Video sources">
                <button id="cvt-tab-results" type="button" role="tab" aria-controls="cvt-video-panel" aria-selected={listTab === "results"} tabIndex={listTab === "results" ? 0 : -1} onKeyDown={(event) => moveInGroup(event, "[role=tab]")} onClick={() => setListTab("results")}>Finished results</button>
                <button id="cvt-tab-targets" type="button" role="tab" aria-controls="cvt-video-panel" aria-selected={listTab === "targets"} tabIndex={listTab === "targets" ? 0 : -1} onKeyDown={(event) => moveInGroup(event, "[role=tab]")} onClick={() => setListTab("targets")}>Uploaded videos</button>
              </div>
              <div id="cvt-video-panel" className="cvt-video-list" role="tabpanel" aria-labelledby={`cvt-tab-${listTab}`}>
                <div className="cvt-video-list-items" role="list" aria-label={listTab === "results" ? "Finished video results" : "Uploaded videos"}>
                  {listTab === "results" ? videoResults.map((result) => (
                    <VideoRow key={`result-${result.name}`} kind="result" name={result.name} size={result.size}
                      image={resultFrameUrl(result.name, 0, 180)} selected={selected?.kind === "result" && selected.id === result.name}
                      onSelect={() => setSelected({ kind: "result", id: result.name })} />
                  )) : videoTargets.map((target) => (
                    <VideoRow key={`target-${target.id}`} kind="target" name={target.name} size={targetSizes[target.id]}
                      image={frameUrl(target.id, 0, 180)} selected={selected?.kind === "target" && selected.id === target.id}
                      onSelect={() => setSelected({ kind: "target", id: target.id })} />
                  ))}
                  {(listTab === "results" ? videoResults.length : videoTargets.length) === 0 && (
                    <p className="cvt-empty">{listTab === "results" ? "No finished videos yet." : "No uploaded videos yet."}</p>
                  )}
                </div>
              </div>
            </section>

            <section className="cvt-section cvt-queue" aria-labelledby="cvt-queue-heading">
              <div className="cvt-section-head"><div><h2 id="cvt-queue-heading">Conversion queue</h2><p>Running work stays here while you use Recast.</p></div></div>
              {history.length ? (
                <div className="cvt-job-list">
                  {history.map((job) => <ConvertJobRow key={job.id} job={job} onCancel={() => void cancelConvert(job.id)} onForget={() => void forgetConvert(job.id)}
                    onOpen={() => { if (job.result) { view(job.result); setPage("studio"); } }} />)}
                </div>
              ) : <p className="cvt-empty">Your conversions will appear here.</p>}
              {runningJobs.length > 0 && <p className="cvt-queue-note">{runningJobs.length} conversion{runningJobs.length === 1 ? " is" : "s are"} active.</p>}
            </section>
          </div>

          <aside className="cvt-right">
            <section className="cvt-section cvt-settings" aria-labelledby="cvt-settings-heading">
              <div className="cvt-section-head"><div><h2 id="cvt-settings-heading">Conversion settings</h2><p>Choose where the video will play and how small it should be.</p></div></div>
              <fieldset className="cvt-control-group">
                <legend>Converter profile</legend>
                <div className="cvt-profile-list" role="radiogroup" aria-label="Converter profile">
                  {CONVERT_PROFILES.map((profile, index) => {
                    const open = openProfileId === profile.id;
                    const activeProfile = detectConverterProfile(preset, goal, maxShrink, smoothGradients);
                    const active = activeProfile === profile.id;
                    return (
                      <article className="cvt-profile-card" key={profile.id}>
                        <button type="button" className="cvt-profile-choice" role="radio" aria-checked={active}
                          tabIndex={active || (activeProfile === null && index === 0) ? 0 : -1}
                          onKeyDown={(event) => moveInGroup(event, "[role=radio]")}
                          onClick={() => applyProfile(profile.id)}>
                          <span className="cvt-radio-dot" aria-hidden />
                          <span><strong>{profile.shortTitle}</strong>
                            {savedProfileId === profile.id && <small className="cvt-profile-default">Default</small>}
                            <small>{profile.sizeCut.split(" (")[0]} · {profile.lengthGuide.split(" (")[0]}</small>
                          </span>
                        </button>
                        <button type="button" className="cvt-profile-info"
                          aria-label={`Details about Converter ${profile.id.toUpperCase()}`} aria-expanded={open}
                          aria-controls={`cvt-profile-info-${profile.id}`}
                          title="Show what this converter achieves and its tradeoffs"
                          onClick={(event) => { event.stopPropagation(); setOpenProfileId(open ? null : profile.id); }}>i</button>
                        <ConverterProfileDetails profile={profile} id={`cvt-profile-info-${profile.id}`} hidden={!open} />
                      </article>
                    );
                  })}
                </div>
              </fieldset>
              <fieldset className="cvt-control-group">
                <legend>Where will you watch it?</legend>
                <div className="cvt-preset-list" role="radiogroup" aria-label="Playback preset">
                  {PRESETS.map((item) => (
                    <button key={item.value} type="button" className="cvt-preset" role="radio" aria-checked={preset === item.value}
                      tabIndex={preset === item.value ? 0 : -1}
                      onKeyDown={(event) => moveInGroup(event, "[role=radio]")}
                      onClick={() => { userEditedProfile.current = true; setPreset(item.value); }}>
                      <span className="cvt-radio-dot" aria-hidden />
                      <span><strong>{item.title}</strong><small>{item.detail}</small></span>
                    </button>
                  ))}
                </div>
                {preset === "smallest" && <Toggle label="Extra-small mode" hint="Prefers software AV1 when available and may take longer. The quality goal still sets the quality target; size savings vary." checked={maxShrink} onChange={(next) => { userEditedProfile.current = true; setMaxShrink(next); }} />}
              </fieldset>

              <fieldset className="cvt-control-group">
                <legend>Quality goal</legend>
                <div className="cvt-goal-list" role="radiogroup" aria-label="Quality goal">
                  {GOALS.map((item) => (
                    <button key={item.value} type="button" role="radio" aria-checked={goal === item.value}
                      tabIndex={goal === item.value ? 0 : -1}
                      onKeyDown={(event) => moveInGroup(event, "[role=radio]")} onClick={() => { userEditedProfile.current = true; setGoal(item.value); }}>
                      <strong>{item.title}</strong><small>{item.detail}</small>
                    </button>
                  ))}
                </div>
                {goal === "target_size" && <TargetSize value={targetMb} invalid={targetSizeInvalid} onChange={setTargetMb} />}
              </fieldset>

              <Toggle label="Smooth noise and gradients" hint="Applies noise and banding reduction across the full frame; fine texture or grain may soften." checked={smoothGradients} onChange={(next) => { userEditedProfile.current = true; setSmoothGradients(next); }} />

              <EstimateSummary estimate={estimate} loading={estimateLoading} error={estimateError} />
              <Button look="solid" className="cvt-start" disabled={!selected || targetSizeInvalid || submitting} onClick={() => void submit()}>
                {submitting ? "Starting…" : "Compress video"}
              </Button>
            </section>
            {selectedName && <p className="cvt-selected-note" title={selectedName}>Selected: <strong>{selectedName}</strong></p>}
          </aside>
        </div>
      </div>
    </Panel>
  );
}

function VideoRow({ kind, name, size, image, selected, onSelect }: {
  kind: SourceRef["kind"]; name: string; size: number | null | undefined; image: string; selected: boolean; onSelect(): void;
}) {
  return (
    <button type="button" className="cvt-video-row" role="listitem" aria-pressed={selected} onClick={onSelect}>
      <img src={image} alt="" loading="lazy" />
      <span className="cvt-video-copy"><strong title={name}>{name}</strong><small>{size && size > 0 ? formatBytes(size)
        : kind === "target" && size === undefined ? "Checking size…" : "Size unavailable"}</small></span>
      <span className="cvt-selected-mark" aria-hidden>{selected ? "Selected" : ""}</span>
    </button>
  );
}

function TargetSize({ value, invalid, onChange }: { value: string; invalid: boolean; onChange(value: string): void }) {
  return (
    <div className="cvt-target-size">
      <label htmlFor="cvt-target-mb">Target file size</label>
      <div className="cvt-target-input"><input id="cvt-target-mb" type="number" inputMode="numeric" min={1} max={50000} value={value}
        aria-invalid={invalid || undefined} aria-describedby={invalid ? "cvt-target-mb-err" : undefined}
        onChange={(event) => onChange(event.target.value)} /><span>MB</span></div>
      {invalid && <p id="cvt-target-mb-err" className="cvt-target-error" role="alert">Enter a target size between 1 and 50,000 MB.</p>}
      <div className="cvt-size-chips" aria-label="Common target sizes">
        {[100, 200, 350, 500].map((size) => <button key={size} type="button" aria-pressed={Number(value) === size} onClick={() => onChange(String(size))}>{size} MB</button>)}
      </div>
    </div>
  );
}

export function EstimateSummary({ estimate, loading, error }: { estimate: ConvertEstimate | null; loading: boolean; error: string | null }) {
  return (
    <section className="cvt-estimate" aria-labelledby="cvt-estimate-heading">
      <div className="cvt-estimate-head"><h3 id="cvt-estimate-heading">Live estimate</h3>{loading && <span>Updating…</span>}</div>
      {estimate ? (
        <>
          <div className="cvt-estimate-sizes"><span><small>Original size</small><strong>{formatBytes(estimate.input_bytes)}</strong></span><span aria-hidden>→</span>
            <span><small>Estimated output</small><strong>~{formatBytes(estimate.estimated_bytes)}</strong></span>
          </div>
          {(() => {
            const ratioText = formatConvertRatio(estimate.input_bytes, estimate.estimated_bytes);
            return <p className={`cvt-estimate-ratio${estimate.estimated_bytes > estimate.input_bytes ? " is-larger" : ""}`}>{ratioText === "Size unavailable" ? ratioText : `~${ratioText}`}</p>;
          })()}
          <p className="cvt-estimate-details">{estimate.width} × {estimate.height} · {formatDuration(estimate.duration)} · {estimate.encoder_label}</p>
          {estimate.warning && <p className="cvt-warning" role="status">{estimate.warning}</p>}
        </>
      ) : error ? <p className="cvt-estimate-placeholder" role="status">{error} You can still start the conversion.</p>
        : loading ? <p className="cvt-estimate-placeholder">Working out the size of this video…</p>
        : <p className="cvt-estimate-placeholder">Choose a video to see its estimated size and playback details.</p>}
    </section>
  );
}

export function ConvertJobRow({ job, onCancel, onForget, onOpen }: {
  job: ConvertJob; onCancel(): void; onForget(): void; onOpen(): void;
}) {
  const active = job.state === "queued" || job.state === "running";
  const outputBytes = job.output_bytes;
  const ratio = outputBytes !== null && outputBytes > 0 ? formatConvertRatio(job.input_bytes, outputBytes) : null;
  const stage = job.state === "error" ? "Failed" : job.state === "cancelled" ? "Stopped" : stageLabel(job);
  const safeProgress = Number.isFinite(job.progress) ? Math.min(1, Math.max(0, job.progress)) : 0;
  const progress = Math.round(safeProgress * 100);
  const doneNote = job.message && job.message !== "Finished" ? job.message : "";
  return (
    <article className="cvt-job" data-state={job.state}>
      <div className="cvt-job-top"><strong title={job.name}>{job.name}</strong><span>{stage}</span></div>
      {active ? <>
        <div className="cvt-progress" role="progressbar" aria-label={`${job.name} conversion progress`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress}>
          <span style={{ width: `${progress}%` }} />
        </div>
        <div className="cvt-job-actions"><small>{progress}%{job.message ? ` · ${job.message}` : ""}</small><Button look="ghost" onClick={onCancel}>Cancel</Button></div>
      </> : job.state === "done" ? <>
        <div className="cvt-job-sizes"><strong>{formatBytes(job.input_bytes)}</strong><span aria-hidden>→</span><strong>{outputBytes === null ? "Size unavailable" : formatBytes(outputBytes)}</strong>
          {ratio && <b>{ratio}</b>}{job.vmaf !== null && <b className="cvt-quality">Quality {job.vmaf.toFixed(1)}</b>}</div>
        <p className="cvt-job-meta">{[job.encoder ?? "Video encoder", doneNote, job.warning].filter(Boolean).join(" · ")}</p>
        <div className="cvt-job-actions">
          {job.result && <><Button look="soft" onClick={onOpen}>Open in studio</Button><a className="btn btn-ghost" href={resultUrl(job.result, true)} download={job.result}>Download</a></>}
          <Button look="ghost" onClick={onForget}>Clear</Button>
        </div>
      </> : <>
        {(() => {
          const detail = job.message || (job.state === "cancelled" ? "Stopped" : "Conversion did not finish.");
          return detail !== stage ? <p className={`cvt-job-meta${job.state === "error" ? " is-error" : ""}`}>{detail}</p> : null;
        })()}
        <div className="cvt-job-actions"><Button look="ghost" onClick={onForget}>Clear</Button></div>
      </>}
    </article>
  );
}
