import type { CSSProperties } from "react";
import type { JobReport, JobStage, StageId, StageState } from "../api/types";
import "./stageSteps.css";

const STATE_ICON: Record<StageState, string> = {
  pending: "○",
  running: "●",
  done: "✓",
  skipped: "–",
  failed: "✕",
};

const STATE_LABEL: Record<StageState, string> = {
  pending: "waiting",
  running: "running",
  done: "done",
  skipped: "skipped",
  failed: "failed",
};

const clamp01 = (value: number) => (Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0);

/** Compact 4-stage render pipeline readout (Scan -> Prepass -> Swap -> Finalize). */
export function StageSteps({
  stages,
  current,
  className,
}: {
  stages?: JobStage[] | null;
  current?: StageId | null;
  className?: string;
}) {
  if (!stages?.length) return null;

  return (
    <ol className={`stage-steps${className ? ` ${className}` : ""}`} aria-label="Pipeline stages">
      {stages.map((stage) => {
        const progress = clamp01(stage.progress);
        const isCurrent = stage.state === "running" || (current != null && stage.id === current && stage.state !== "done" && stage.state !== "skipped");
        const stateText = STATE_LABEL[stage.state] ?? stage.state;
        const pctText = stage.state === "running" ? ` ${Math.round(progress * 100)}%` : "";
        const tooltip = stage.detail ? `${stage.label}: ${stage.detail}` : `${stage.label}: ${stateText}`;
        const label = `${stage.label}: ${stateText}${pctText}${stage.detail ? `, ${stage.detail}` : ""}`;
        return (
          <li
            key={stage.id}
            className="stage-step"
            data-state={stage.state}
            aria-label={label}
            aria-current={isCurrent ? "step" : undefined}
            title={tooltip}
          >
            <span className="stage-step-head">
              <span className="stage-step-icon" aria-hidden>{STATE_ICON[stage.state] ?? "○"}</span>
              <span className="stage-step-label">{stage.label}</span>
            </span>
            {stage.state === "running" && (
              <span className="stage-step-track" aria-hidden>
                <span className="stage-step-fill" style={{ "--stage-p": progress } as CSSProperties} />
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** Compact single-line summary for a finished job's pipeline report. */
export function StageReportSummary({
  report,
  className,
}: {
  report?: JobReport | null;
  className?: string;
}) {
  if (!report) return null;

  const skipped = Math.round(Math.min(100, Math.max(0, Number.isFinite(report.skipped_frames_pct) ? report.skipped_frames_pct : 0)));
  const parts = [`${skipped}% of frames skipped (no face)`];
  if (Number.isFinite(report.effective_fps) && report.effective_fps > 0) {
    parts.push(`${report.effective_fps.toFixed(1)} fps effective`);
  }
  parts.push(report.verified ? "verified" : "not verified");
  const warnings = report.warnings?.filter(Boolean) ?? [];
  if (warnings.length) {
    parts.push(`${warnings.length} ${warnings.length === 1 ? "warning" : "warnings"}`);
  }
  const tooltip = warnings.length ? warnings.join("\n") : undefined;

  return (
    <p
      className={`stage-report${report.verified ? "" : " is-unverified"}${className ? ` ${className}` : ""}`}
      title={tooltip}
    >
      {parts.join(" · ")}
    </p>
  );
}
