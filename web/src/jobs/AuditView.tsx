/* The detailed view of one job's audit, the same for a running job and a finished one.
   Movement follows the app: cards arrive with a spring, nothing loops, and while a swap renders the bars jump like
   the app's job bars do (audit.css), so watching the job does not slow it. Lite mode turns it all off (App.tsx). */
import { useState, type PointerEvent } from "react";
import { AnimatePresence, motion } from "motion/react";
import type { AuditFinding, AuditModel, ConvertJob, SwapAudit } from "../api/types";
import { formatDuration, formatMilliseconds, formatPercent, runSeconds } from "./AuditHistory";
import { clockTime, convertEta, outputChecks, series, speedSeries, stageSpans, stageViews, swapSpeed, swapSteps, type StageView } from "./audit-model";
import "./audit.css";

const EASE = [0.2, 0.9, 0.25, 1] as const;
// An estimate is shown in whole seconds; decimals would promise more than it knows.
const left = (seconds: number) => (seconds < 60 ? `${Math.round(seconds)} s` : formatDuration(Math.round(seconds)));
const enter = (index: number) => ({
  initial: { opacity: 0, y: 16, rotateX: -10 }, animate: { opacity: 1, y: 0, rotateX: 0 },
  transition: { duration: 0.4, ease: EASE, delay: index * 0.045 },
});

function Fill({ value }: { value: number }) {
  return (
    <span className="au-track" aria-hidden>
      <span className="au-fill" style={{ transform: `scaleX(${Math.max(0, Math.min(1, value))})` }} />
    </span>
  );
}

const LEVEL_ICON: Record<AuditFinding["level"], string> = { bad: "⛔", warn: "⚠️", info: "ℹ️", ok: "✅" };
const LEVEL_LABEL: Record<AuditFinding["level"], string> = { bad: "Problem", warn: "Check this", info: "Note", ok: "Healthy" };

export function Health({ findings }: { findings: readonly AuditFinding[] }) {
  const worst = findings[0]?.level ?? "ok";
  return <span className={`au-health is-${worst}`}><span aria-hidden>{LEVEL_ICON[worst]}</span> {LEVEL_LABEL[worst]}</span>;
}

function Findings({ findings }: { findings: readonly AuditFinding[] }) {
  return (
    <section className="au-block" aria-label="Findings">
      <h4>What Recast noticed</h4>
      <ul className="au-findings">
        <AnimatePresence initial={false}>
          {findings.map((one) => (
            <motion.li key={one.id} className={`au-finding is-${one.level}`}
              initial={{ opacity: 0, x: -18 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, scale: 0.96 }}
              transition={{ type: "spring", stiffness: 420, damping: 30 }}>
              <span className="au-finding-icon" aria-label={LEVEL_LABEL[one.level]}>{LEVEL_ICON[one.level]}</span>
              <div>
                <b>{one.title}</b>
                <p>{one.detail}</p>
                {one.action && <p className="au-do">{one.action}</p>}
              </div>
            </motion.li>
          ))}
        </AnimatePresence>
      </ul>
    </section>
  );
}

function Tile({ label, children, note, index }: { label: string; children: React.ReactNode; note?: string; index: number }) {
  return (
    <motion.li className="au-tile" {...enter(index)}>
      <span className="au-tile-label">{label}</span>
      <b className="au-tile-value">{children}</b>
      {note && <span className="au-note">{note}</span>}
    </motion.li>
  );
}

function Headline({ record, convert, now }: { record: SwapAudit; convert: ConvertJob | null; now: number }) {
  const running = record.outcome === "running";
  const forecast = record.analysis?.forecast;
  const usual = record.analysis?.usual;
  const { done, total } = record.frame_counts;
  const elapsed = runSeconds(record);
  const speed = running ? record.analysis?.live?.fps ?? null : swapSpeed(record);
  const after = [["finalize", "checking"], ["convert", "converting"]].filter(([part]) => forecast && part in forecast.parts).map(([, word]) => word);
  if (!running && convert?.state === "running") {
    const eta = convertEta(convert);
    return (
      <ul className="au-tiles">
        <Tile index={0} label="Time left" note="To convert, from its progress so far">{eta != null ? left(eta) : "…"}</Tile>
        <Tile index={1} label="Finishes at">{eta != null ? clockTime(now / 1000 + eta, now) : "…"}</Tile>
        <Tile index={2} label="Converted">{formatPercent(convert.progress * 100)}</Tile>
        <Tile index={3} label="The swap took" note={speed ? `${speed.toFixed(1)} fps` : undefined}>
          {elapsed !== null ? formatDuration(elapsed) : "Not recorded"}
        </Tile>
      </ul>
    );
  }
  const timeLeftNote = forecast?.basis
    ? `From ${forecast.basis}${after.length ? `, plus ${after.join(" and ")}` : ""}`
    : forecast?.eta_s != null && after.length
      ? `Estimating ${after.join(" and ")}`
      : "Measuring the speed";
  return (
    <ul className="au-tiles">
      {running ? (
        <>
          <Tile index={0} label="Time left" note={timeLeftNote}>
            {forecast?.eta_s != null ? left(forecast.eta_s) : "…"}
          </Tile>
          <Tile index={1} label="Finishes at" note={forecast?.unknown.length ? `Not counting ${forecast.unknown.join(" and ")}` : undefined}>
            {forecast?.eta_s != null ? clockTime(now / 1000 + forecast.eta_s, now) : "…"}
          </Tile>
        </>
      ) : (
        <>
          <Tile index={0} label="Total time">{elapsed !== null ? formatDuration(elapsed) : "Not recorded"}</Tile>
          <Tile index={1} label="Finished">{clockTime(record.finished, now)}</Tile>
        </>
      )}
      <Tile index={2} label={running ? "Speed now" : "Swap speed"}
        note={usual?.fps ? `Usually ${usual.fps.toFixed(1)} fps` : "No earlier run to compare"}>
        {speed ? `${speed.toFixed(1)} fps` : "…"}
      </Tile>
      <Tile index={3} label="Frames" note={`${formatPercent(total ? (done / total) * 100 : 0)} of ${total.toLocaleString()}`}>
        {done.toLocaleString()}
      </Tile>
    </ul>
  );
}

const STATE_LABEL: Record<StageView["state"], string> = { pending: "Waiting", running: "Running", done: "Done", skipped: "Skipped", failed: "Failed" };

function Steps({ record }: { record: SwapAudit }) {
  const steps = swapSteps(record);
  if (!steps.length) return null;
  const most = Math.max(...steps.map((one) => one.ms));
  return (
    <ol className="au-steps" aria-label="What each frame goes through">
      {steps.map((step, index) => (
        <motion.li key={step.id} className={`au-step${step.active ? " is-active" : ""}`} title={step.about} {...enter(index)}>
          <span className="au-step-name">{step.label}</span>
          <b>{formatMilliseconds(step.ms)}</b>
          <span className="au-note">per {step.per}</span>
          <Fill value={step.ms / most} />
        </motion.li>
      ))}
    </ol>
  );
}

function Pipeline({ record, convert }: { record: SwapAudit; convert: ConvertJob | null }) {
  const stages = stageViews(record, convert);
  if (!stages.length) return null;
  return (
    <section className="au-block">
      <h4>Pipeline</h4>
      <ol className="au-pipeline" aria-label="Pipeline stages">
        {stages.map((stage, index) => (
          <motion.li key={stage.id} className="au-stage" data-state={stage.state} {...enter(index)}
            aria-current={stage.state === "running" ? "step" : undefined}>
            <span className="au-stage-mark" aria-hidden>{stage.icon}</span>
            <div className="au-stage-body">
              <div className="au-stage-head">
                <b>{stage.label}</b>
                <span className="au-chip">{STATE_LABEL[stage.state]}{stage.state === "running" ? ` · ${Math.floor(stage.progress * 100)}%` : ""}</span>
                <span className="au-stage-time">
                  {stage.seconds != null ? formatDuration(stage.seconds) : ""}
                  {stage.eta != null ? ` · ${left(stage.eta)} left` : ""}
                  {stage.rate != null && stage.state !== "skipped" && stage.id !== "finalize" ? ` · ${stage.rate.toFixed(1)} fps average` : ""}
                </span>
              </div>
              {stage.state === "running" && <Fill value={stage.progress} />}
              <p className="au-note">{stage.about}</p>
              {stage.detail && <p className="au-detail">{stage.detail}</p>}
              {stage.id === "swap" && <Steps record={record} />}
            </div>
          </motion.li>
        ))}
      </ol>
    </section>
  );
}

function Bottleneck({ record }: { record: SwapAudit }) {
  const found = record.analysis?.bottleneck;
  if (!found) return null;
  const rows: [string, number][] = [
    ["Swap workers busy", found.workers_busy], ["Waiting for the video to be read", found.shares.decode ?? 0],
    ["Waiting for faces to be found", found.shares.tracking ?? 0], ["Waiting for the encoder", found.shares.encode ?? 0],
  ];
  return (
    <section className="au-block" aria-label="What limits the speed">
      <h4>What limits the speed: {found.label}</h4>
      <p className="au-note">{found.detail}</p>
      <ul className="au-bars">
        {rows.map(([label, value]) => (
          <li key={label}>
            <span>{label}</span><b>{formatPercent(Math.min(1, value) * 100)}</b>
            <Fill value={value} />
          </li>
        ))}
      </ul>
    </section>
  );
}

const VERDICT: Record<AuditModel["verdict"], [string, string]> = {
  normal: ["✓", "Normal"], fast: ["✓", "Faster than usual"], slow: ["▲", "Slower"], very_slow: ["⛔", "Much slower"],
  no_reference: ["·", "First run"],
};

function Models({ record }: { record: SwapAudit }) {
  const rows = record.analysis?.models ?? [];
  if (!rows.length) return null;
  return (
    <section className="au-block">
      <h4>Each model</h4>
      <div className="au-scroll">
        <table className="au-table">
          <thead>
            <tr><th scope="col">Model</th><th scope="col">Typical call</th><th scope="col">Usual</th><th scope="col">Speed</th>
              <th scope="col">Slowest 5%</th><th scope="col">Calls</th><th scope="col">Share</th></tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id}>
                <th scope="row">{row.label}{row.model && <small>{row.model}</small>}</th>
                <td>{row.p50_ms != null || row.avg_ms != null ? formatMilliseconds((row.p50_ms ?? row.avg_ms) as number) : "—"}</td>
                <td>{row.usual_ms != null ? formatMilliseconds(row.usual_ms) : "—"}</td>
                <td><span className={`au-verdict is-${row.verdict}`}><span aria-hidden>{VERDICT[row.verdict][0]}</span> {VERDICT[row.verdict][1]}{row.ratio != null && row.verdict !== "normal" ? ` (${row.ratio.toFixed(1)}×)` : ""}</span></td>
                <td>{row.p95_ms != null ? formatMilliseconds(row.p95_ms) : "—"}</td>
                <td>{row.calls.toLocaleString()}</td>
                <td><span className="au-share">{formatPercent(row.share * 100)}<Fill value={row.share} /></span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {record.timing_basis && <p className="au-note">{record.timing_basis}</p>}
    </section>
  );
}

const W = 320, H = 96;
type Sum = "now" | "average" | "peak";
/** Every chart spans the whole job, so a dip in one lines up with the others. */
function Chart({ title, points, unit, end, sum, most, usual }: {
  title: string; points: [number, number][]; unit: string; end: number; sum: Sum; most?: number; usual?: number | null;
}) {
  const [at, setAt] = useState<number | null>(null);
  if (points.length < 2) return null;
  const values = points.map((point) => point[1]);
  let maxVal = 0;
  let sumVal = 0;
  for (const value of values) {
    if (value > maxVal) maxVal = value;
    sumVal += value;
  }
  const top = most !== undefined && Number.isFinite(most) && most > 0
    ? most
    : Math.max(1, usual ?? 0, maxVal) * 1.1;
  const x = (t: number) => (t / (end || 1)) * W;
  const y = (value: number) => H - (Math.max(0, Math.min(value, top)) / top) * H;
  const line = points.map(([t, value], index) => `${index ? "L" : "M"}${x(t).toFixed(1)} ${y(value).toFixed(1)}`).join("");
  const shown = at === null ? null : points[at] ?? null;
  const summary = sum === "now" ? values[values.length - 1]
    : sum === "peak" ? maxVal : sumVal / values.length;
  const show = (value: number) => `${value >= 100 ? Math.round(value) : value.toFixed(1)}${unit}`;
  const point = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const t = ((event.clientX - box.left) / Math.max(1, box.width)) * end;
    let nearest = 0;
    for (let index = 1; index < points.length; index++) if (Math.abs(points[index][0] - t) < Math.abs(points[nearest][0] - t)) nearest = index;
    setAt(nearest);
  };
  return (
    <figure className="au-chart">
      <figcaption>
        <span>{title}</span>
        <b>{show(shown ? shown[1] : summary)}</b>
        <small>{shown ? `at ${formatDuration(Math.round(shown[0]))}` : sum}</small>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${title}: ${show(summary)} ${sum}`}
        onPointerMove={point} onPointerLeave={() => setAt(null)}>
        <line className="au-axis" x1="0" x2={W} y1={H} y2={H} />
        {usual != null && <line className="au-usual" x1="0" x2={W} y1={y(usual)} y2={y(usual)} />}
        <path className="au-area" d={`${line}L${x(points[points.length - 1][0]).toFixed(1)} ${H}L${x(points[0][0]).toFixed(1)} ${H}Z`} />
        <motion.path className="au-line" d={line} initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.7, ease: EASE }} />
        {shown && <line className="au-cross" x1={x(shown[0])} x2={x(shown[0])} y1="0" y2={H} />}
      </svg>
      <div className="au-axis-labels" aria-hidden><span>0 to {show(top)}</span>{usual != null && <span>dashed: usual {show(usual)}</span>}<span>{formatDuration(Math.round(end))}</span></div>
    </figure>
  );
}

function Charts({ record }: { record: SwapAudit }) {
  const fps = speedSeries(record), load = series(record, "gpu"), memory = series(record, "vram_gb"), temp = series(record, "temp");
  if (Math.max(fps.length, load.length, memory.length, temp.length) < 2) return null;
  const done = series(record, "done");
  let end = 0;
  for (const list of [done, fps, load, memory, temp]) {
    for (const [t] of list) if (t > end) end = t;
  }
  const vramTotal = record.host?.vram_total_gb;
  const live = record.outcome === "running";
  const typical: Sum = live ? "now" : "average", most: Sum = live ? "now" : "peak";
  return (
    <section className="au-block">
      <h4>Over time{record.host?.gpu_name ? ` · ${record.host.gpu_name}` : ""}</h4>
      <div className="au-charts">
        <Chart title="Speed" points={fps} unit=" fps" end={end} sum={typical} usual={record.analysis?.usual.fps} />
        <Chart title="Graphics card load" points={load} unit="%" end={end} sum={typical} most={100} />
        <Chart title="Graphics memory" points={memory} unit=" GB" end={end} sum={most} most={vramTotal && vramTotal > 0 ? vramTotal : undefined} />
        <Chart title="Graphics card temperature" points={temp} unit=" °C" end={end} sum={most} />
      </div>
    </section>
  );
}

function Spans({ record }: { record: SwapAudit }) {
  const spans = stageSpans(record);
  if (spans.length < 2) return null;
  const end = Math.max(...spans.map((one) => one.to)) || 1;
  return (
    <section className="au-block">
      <h4>When each stage ran</h4>
      <ul className="au-spans">
        {spans.map((one, index) => (
          <li key={one.id}>
            <span>{one.label}</span>
            <span className="au-lane" aria-hidden>
              <motion.span className="au-span" style={{ left: `${(one.from / end) * 100}%`, width: `${((one.to - one.from) / end) * 100}%` }}
                initial={{ scaleX: 0 }} animate={{ scaleX: 1 }} transition={{ duration: 0.45, ease: EASE, delay: index * 0.07 }} />
            </span>
            <b>{formatDuration(one.to - one.from)}</b>
          </li>
        ))}
      </ul>
      <p className="au-note">Stages overlap: faces are found for later frames while earlier ones are swapped.</p>
    </section>
  );
}

function Checks({ record }: { record: SwapAudit }) {
  const checks = outputChecks(record.report ?? {});
  if (!checks.length) return null;
  const passed = checks.filter((one) => one.passed).length;
  return (
    <section className="au-block">
      <h4>Checks on the result: {passed} of {checks.length} passed</h4>
      <ul className="au-checks">
        {checks.map((one) => (
          <li key={one.key} className={one.passed ? "is-ok" : "is-bad"}>
            <span aria-label={one.passed ? "passed" : "not passed"}>{one.passed ? "✓" : "✕"}</span> {one.label}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function AuditView({ record, convert = null, now = Date.now() }: { record: SwapAudit; convert?: ConvertJob | null; now?: number }) {
  return (
    <div className="au">
      <Headline record={record} convert={convert} now={now} />
      <Findings findings={record.analysis?.findings ?? []} />
      <Pipeline record={record} convert={convert} />
      <Bottleneck record={record} />
      <Models record={record} />
      <Charts record={record} />
      <Spans record={record} />
      <Checks record={record} />
    </div>
  );
}
