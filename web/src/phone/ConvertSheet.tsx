import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type { ConvertEstimate, ConvertGoal, ConvertPreset } from "../api/types";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { formatConvertRatio, formatDuration, GOALS, makeConvertRequest, PRESETS } from "../convert/helpers";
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
  const [preset, setPreset] = useState<ConvertPreset>("everywhere");
  const [goal, setGoal] = useState<ConvertGoal>("auto");
  const [targetMb, setTargetMb] = useState("200");
  const [maxShrink, setMaxShrink] = useState(false);
  const [smoothGradients, setSmoothGradients] = useState(false);
  const [estimate, setEstimate] = useState<ConvertEstimate | null>(null);
  const [estimateError, setEstimateError] = useState<string | null>(null);
  const [estimateLoading, setEstimateLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const request = useMemo(() => makeConvertRequest({ kind: sourceKind, id: sourceId }, preset, goal, targetMb, maxShrink, smoothGradients),
    [sourceKind, sourceId, preset, goal, targetMb, maxShrink, smoothGradients]);

  useEffect(() => {
    setEstimate(null);
    setEstimateError(null);
    setEstimateLoading(false);
    setSubmitting(false);
    if (!open) return;
    setPreset("everywhere");
    setGoal("auto");
    setTargetMb("200");
    setMaxShrink(false);
    setSmoothGradients(false);
  }, [open, sourceKind, sourceId]);

  useEffect(() => {
    if (!open || !sourceId) return;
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
  }, [open, request, sourceId]);

  const submit = async () => {
    if (!sourceId || submitting) return;
    setSubmitting(true);
    try {
      const job = await startConvert(request);
      if (job) {
        toast("Compressing started", "info");
        onClose();
      }
    } finally { setSubmitting(false); }
  };

  return (
    <Sheet open={open} onClose={onClose} title="Compress video">
      <div className="cvt-phone-content">
        <div className="cvt-phone-file">
          <strong title={name}>{name}</strong>
          <span>{size && size > 0 ? formatBytes(size) : estimate ? formatBytes(estimate.input_bytes) : "Video size"}</span>
        </div>

        <fieldset className="cvt-phone-group">
          <legend>Where will you watch it?</legend>
          <div className="cvt-phone-options" role="radiogroup" aria-label="Playback preset">
            {PRESETS.map((item) => <button key={item.value} type="button" role="radio" aria-checked={preset === item.value}
              onClick={() => setPreset(item.value)}><strong>{item.title}</strong><small>{item.detail}</small></button>)}
          </div>
          {preset === "smallest" && <PhoneToggle label="Extra-small mode" hint="Slower, saves about 20% more." checked={maxShrink} onChange={setMaxShrink} />}
        </fieldset>

        <fieldset className="cvt-phone-group">
          <legend>Quality goal</legend>
          <div className="cvt-phone-goals" role="radiogroup" aria-label="Quality goal">
            {GOALS.map((item) => <button key={item.value} type="button" role="radio" aria-checked={goal === item.value}
              onClick={() => setGoal(item.value)}>{item.title}</button>)}
          </div>
          {goal === "target_size" && <div className="cvt-phone-target">
            <label htmlFor="cvt-phone-target-mb">Target size in MB</label>
            <input id="cvt-phone-target-mb" type="number" inputMode="numeric" min={1} max={50000} value={targetMb} onChange={(event) => setTargetMb(event.target.value)} />
            <div className="cvt-phone-chips" aria-label="Common target sizes">
              {[100, 200, 350, 500].map((value) => <button key={value} type="button" aria-pressed={Number(targetMb) === value}
                onClick={() => setTargetMb(String(value))}>{value} MB</button>)}
            </div>
          </div>}
        </fieldset>

        <PhoneToggle label="Clean dark gradients" hint="Gently smooths shadow banding on dark walls and skies." checked={smoothGradients} onChange={setSmoothGradients} />

        <section className="cvt-phone-estimate" aria-labelledby="cvt-phone-estimate-title">
          <div className="cvt-phone-estimate-head"><h3 id="cvt-phone-estimate-title">Live estimate</h3>{estimateLoading && <span>Updating…</span>}</div>
          {estimate ? <>
            <p><span>Original size</span><strong>{formatBytes(estimate.input_bytes)}</strong></p>
            <p><span>Estimated output</span><strong>~{formatBytes(estimate.estimated_bytes)}</strong></p>
            <p className="cvt-phone-ratio">~{formatConvertRatio(estimate.input_bytes, estimate.estimated_bytes)}</p>
            <small>{estimate.width} × {estimate.height} · {formatDuration(estimate.duration)} · {estimate.encoder_label}</small>
            {estimate.warning && <p className="cvt-phone-warning" role="status">{estimate.warning}</p>}
          </> : estimateError ? <p className="cvt-phone-estimate-note" role="status">{estimateError} You can still start the conversion.</p>
            : <p className="cvt-phone-estimate-note">{size && size > 0 ? `Original size: ${formatBytes(size)}.` : "Getting the video size and estimate…"}</p>}
        </section>

        <Button look="solid" className="ph-wide-btn cvt-phone-start" disabled={!sourceId || submitting} onClick={() => void submit()}>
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
