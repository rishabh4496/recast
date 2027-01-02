import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type { ConvertEstimate, ConvertGoal, ConvertPreset, ConvertProfileId } from "../api/types";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { ConverterProfileDetails } from "../convert/ConverterProfileDetails";
import { converterProfileById, CONVERT_PROFILES, formatConvertRatio, formatDuration, GOALS, makeConvertRequest, PRESETS, validTargetMb } from "../convert/helpers";
import { Button } from "../ui/ui";
import { Sheet } from "./Sheet";

export function ConvertSheet({ open, onClose, sourceKind, sourceId, name, size }: {
  open: boolean;
  onClose: () => void;
  sourceKind: "target" | "result";
  sourceId: string;
  name: string;
  size?: number;
}) {
  const startConvert = useStore((state) => state.startConvert);
  const toast = useStore((state) => state.toast);
  const settings = useStore((state) => state.settings);
  const savedProfileId = settings?.converter_profile ?? "a";
  const savedProfileRef = useRef(savedProfileId);
  savedProfileRef.current = savedProfileId;
  const sessionRef = useRef(0);
  const [preset, setPreset] = useState<ConvertPreset>(() => converterProfileById(savedProfileId).settings.preset);
  const [goal, setGoal] = useState<ConvertGoal>(() => converterProfileById(savedProfileId).settings.goal);
  const [targetMb, setTargetMb] = useState("200");
  const [maxShrink, setMaxShrink] = useState(() => converterProfileById(savedProfileId).settings.maxShrink);
  const [smoothGradients, setSmoothGradients] = useState(() => converterProfileById(savedProfileId).settings.smoothGradients);
  const [openProfileId, setOpenProfileId] = useState<ConvertProfileId | null>(null);
  const [estimate, setEstimate] = useState<ConvertEstimate | null>(null);
  const [estimateError, setEstimateError] = useState<string | null>(null);
  const [estimateLoading, setEstimateLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  // A blank or out-of-range target size must not be sent: the request would quietly use a different size.
  const targetReady = goal !== "target_size" || validTargetMb(targetMb) !== null;

  const request = useMemo(() => makeConvertRequest({ kind: sourceKind, id: sourceId }, preset, goal, targetMb, maxShrink, smoothGradients),
    [sourceKind, sourceId, preset, goal, targetMb, maxShrink, smoothGradients]);

  useEffect(() => {
    sessionRef.current += 1;
    setEstimate(null);
    setEstimateError(null);
    setEstimateLoading(false);
    setSubmitting(false);
    if (!open) return;
    // Reset only when opening or changing source; background profile updates must not wipe in-progress edits.
    const profile = converterProfileById(savedProfileRef.current);
    setPreset(profile.settings.preset);
    setGoal(profile.settings.goal);
    setTargetMb("200");
    setMaxShrink(profile.settings.maxShrink);
    setSmoothGradients(profile.settings.smoothGradients);
    setOpenProfileId(null);
  }, [open, sourceKind, sourceId]);

  const applyProfile = (id: ConvertProfileId) => {
    const profile = converterProfileById(id);
    setPreset(profile.settings.preset);
    setGoal(profile.settings.goal);
    setMaxShrink(profile.settings.maxShrink);
    setSmoothGradients(profile.settings.smoothGradients);
  };

  useEffect(() => {
    if (!open || !sourceId) return;
    if (!targetReady) {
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
      api.convertEstimate(request, controller.signal).then((value) => { if (current) setEstimate(value); }).catch((error) => {
        if (current && !(error instanceof Error && error.name === "AbortError")) {
          setEstimate(null);
          setEstimateError(error instanceof Error ? error.message : "Could not estimate this conversion.");
        }
      }).finally(() => { if (current) setEstimateLoading(false); });
    }, 250);
    return () => { current = false; window.clearTimeout(timer); controller.abort(); };
  }, [open, request, sourceId, targetReady]);

  const submit = async () => {
    if (!sourceId || submitting || !targetReady) return;
    const session = sessionRef.current;
    setSubmitting(true);
    try {
      const job = await startConvert(request);
      if (job) {
        toast("Compressing started", "info");
        if (sessionRef.current === session) onClose();
      }
    } finally {
      if (sessionRef.current === session) setSubmitting(false);
    }
  };

  return (
    <Sheet open={open} onClose={onClose} title="Compress video">
      <div className="cvt-phone-content">
        <div className="cvt-phone-file">
          <strong title={name}>{name}</strong>
          <span>{size && size > 0 ? formatBytes(size) : estimate ? formatBytes(estimate.input_bytes) : "Video size"}</span>
        </div>

        <fieldset className="cvt-phone-group">
          <legend>Converter profile</legend>
          <div className="cvt-phone-profiles" role="radiogroup" aria-label="Converter profile">
            {CONVERT_PROFILES.map((profile) => {
              const openInfo = openProfileId === profile.id;
              const selected = preset === profile.settings.preset && goal === profile.settings.goal &&
                maxShrink === profile.settings.maxShrink && smoothGradients === profile.settings.smoothGradients;
              return (
                <article className={`cvt-phone-profile${selected ? " is-selected" : ""}`} key={profile.id}>
                  <button type="button" role="radio" aria-checked={selected}
                    className="cvt-phone-profile-choice" onClick={() => applyProfile(profile.id)}>
                    <span className="cvt-radio-dot" aria-hidden />
                    <span><strong>{profile.shortTitle}</strong>
                      {savedProfileId === profile.id && <small className="cvt-phone-profile-default">Default</small>}
                      <small>{profile.sizeCut.split(" (")[0]} · {profile.sizeCut.match(/\((.*)\)/)?.[1]}</small>
                      <small>{profile.lengthGuide.split(" (")[0]}</small>
                    </span>
                  </button>
                  <button type="button" className="cvt-phone-profile-info"
                    aria-label={`Details about Converter ${profile.id.toUpperCase()}`} aria-expanded={openInfo}
                    aria-controls={`cvt-phone-profile-info-${profile.id}`}
                    title="Show what this converter achieves and its tradeoffs"
                    onClick={(event) => { event.stopPropagation(); setOpenProfileId(openInfo ? null : profile.id); }}>i</button>
                  <ConverterProfileDetails profile={profile} id={`cvt-phone-profile-info-${profile.id}`} hidden={!openInfo} />
                </article>
              );
            })}
          </div>
        </fieldset>

        <fieldset className="cvt-phone-group">
          <legend>Where will you watch it?</legend>
          <div className="cvt-phone-options" role="radiogroup" aria-label="Playback preset">
            {PRESETS.map((item) => <button key={item.value} type="button" role="radio" aria-checked={preset === item.value}
              onClick={() => setPreset(item.value)}><strong>{item.title}</strong><small>{item.detail}</small></button>)}
          </div>
          {preset === "smallest" && <PhoneToggle label="Extra-small mode" hint="Prefers software AV1 when available and may take longer. The quality goal still sets the quality target; size savings vary." checked={maxShrink} onChange={setMaxShrink} />}
        </fieldset>

        <fieldset className="cvt-phone-group">
          <legend>Quality goal</legend>
          <div className="cvt-phone-goals" role="radiogroup" aria-label="Quality goal">
            {GOALS.map((item) => <button key={item.value} type="button" role="radio" aria-checked={goal === item.value}
              onClick={() => setGoal(item.value)}>{item.title}</button>)}
          </div>
          {goal === "target_size" && <div className="cvt-phone-target">
            <label htmlFor="cvt-phone-target-mb">Target size in MB</label>
            <input id="cvt-phone-target-mb" type="number" inputMode="numeric" min={1} max={50000} value={targetMb} aria-invalid={!targetReady}
              onChange={(event) => setTargetMb(event.target.value)} />
            {!targetReady && <small className="cvt-phone-warning" role="status">Type a size from 1 to 50,000 MB to start.</small>}
            <div className="cvt-phone-chips" aria-label="Common target sizes">
              {[100, 200, 350, 500].map((value) => <button key={value} type="button" aria-pressed={Number(targetMb) === value}
                onClick={() => setTargetMb(String(value))}>{value} MB</button>)}
            </div>
          </div>}
        </fieldset>

        <PhoneToggle label="Smooth noise and gradients" hint="Applies noise and banding reduction across the full frame; fine texture or grain may soften." checked={smoothGradients} onChange={setSmoothGradients} />

        <section className="cvt-phone-estimate" aria-labelledby="cvt-phone-estimate-title">
          <div className="cvt-phone-estimate-head"><h3 id="cvt-phone-estimate-title">Live estimate</h3>{estimateLoading && <span>Updating…</span>}</div>
          {estimate ? <>
            <p><span>Original size</span><strong>{formatBytes(estimate.input_bytes)}</strong></p>
            <p><span>Estimated output</span><strong>~{formatBytes(estimate.estimated_bytes)}</strong></p>
            <p className="cvt-phone-ratio">~{formatConvertRatio(estimate.input_bytes, estimate.estimated_bytes)}</p>
            <small>{estimate.width} × {estimate.height} · {formatDuration(estimate.duration)} · {estimate.encoder_label}</small>
            {estimate.warning && <p className="cvt-phone-warning" role="status">{estimate.warning}</p>}
          </> : !targetReady ? <p className="cvt-phone-estimate-note">Enter a valid target size to update the estimate.</p>
            : estimateError ? <p className="cvt-phone-estimate-note" role="status">{estimateError} You can still start the conversion.</p>
            : <p className="cvt-phone-estimate-note">{size && size > 0 ? `Original size: ${formatBytes(size)}.` : "Getting the video size and estimate…"}</p>}
        </section>

        <Button look="solid" className="ph-wide-btn cvt-phone-start" disabled={!sourceId || submitting || !targetReady} onClick={() => void submit()}>
          {submitting ? "Starting…" : "Start compressing"}
        </Button>
      </div>
    </Sheet>
  );
}

function PhoneToggle({ label, hint, checked, onChange }: { label: string; hint: string; checked: boolean; onChange(value: boolean): void }) {
  return <label className="cvt-phone-toggle"><span><strong>{label}</strong><small>{hint}</small></span>
    <input type="checkbox" role="switch" aria-label={label} checked={checked} onChange={(event) => onChange(event.target.checked)} /></label>;
}
