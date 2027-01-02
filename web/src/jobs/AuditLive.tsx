/* The job that runs now, read from the server once a second while this is on screen. */
import { useEffect, useMemo, useState } from "react";
import { motion } from "motion/react";
import { api } from "../api/client";
import type { Job, SwapAudit } from "../api/types";
import { useStore } from "../store";
import { AuditView, Health } from "./AuditView";
import { activeConvert, liveJobs } from "./audit-model";
import "./audit.css";

const EVERY_MS = 1000;

function LiveJob({ job }: { job: Job }) {
  const converts = useStore((s) => s.converts);
  const [record, setRecord] = useState<SwapAudit | null>(null);
  const [problem, setProblem] = useState("");
  const [visible, setVisible] = useState(() => !document.hidden);

  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  // The next reading is asked for only after the last one arrived, so a slow answer never piles up requests.
  useEffect(() => {
    if (!visible) return;
    let stopped = false;
    let timer = 0;
    const read = async () => {
      try {
        const value = await api.liveJobAudit(job.id);
        if (stopped) return;
        setRecord(value);
        setProblem("");
      } catch (error) {
        if (stopped) return;
        setProblem(error instanceof Error ? error.message : String(error));
      }
      timer = window.setTimeout(() => void read(), EVERY_MS);
    };
    void read();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [job.id, job.state, visible]);

  const name = job.targets.join(", ");
  const convert = activeConvert(job.results, converts);
  return (
    <motion.article className="au-live" aria-label={`Live audit of ${name}`}
      initial={{ opacity: 0, y: 30, rotateX: -18 }} animate={{ opacity: 1, y: 0, rotateX: 0 }} transition={{ duration: 0.4, ease: [0.2, 0.9, 0.25, 1] }}>
      <header className="au-live-head">
        {/* One beat per new reading, so a frozen screen and a live one can be told apart. */}
        <motion.span key={record?.analysis?.live?.t ?? 0} className="au-beat" aria-hidden
          initial={{ scale: 2, opacity: 0.35 }} animate={{ scale: 1, opacity: 1 }} transition={{ duration: 0.5 }} />
        <div>
          <h3>{job.state === "running" ? "Running now" : "Converting now"}</h3>
          <p title={name}>{name}</p>
        </div>
        {record?.analysis && <Health findings={record.analysis.findings} />}
      </header>
      {problem && <p className="job-audit-error" role="status">Live numbers could not be read: {problem}</p>}
      {record ? <AuditView record={record} convert={convert} /> : !problem && <p className="job-audit-empty">Reading the job…</p>}
    </motion.article>
  );
}

export function AuditLive() {
  const jobs = useStore((s) => s.jobs);
  const converts = useStore((s) => s.converts);
  const live = useMemo(() => liveJobs(jobs, converts), [jobs, converts]);
  const queued = jobs.filter((job) => job.state === "queued").length;
  return (
    <section className="au-now" aria-label="Live audit">
      {live.map((job) => <LiveJob key={job.id} job={job} />)}
      {!live.length && <p className="au-idle">Nothing is running. Start a swap and every stage of it shows here, live.</p>}
      {queued > 0 && <p className="au-note">{queued} more {queued === 1 ? "job is" : "jobs are"} waiting in the queue.</p>}
    </section>
  );
}
