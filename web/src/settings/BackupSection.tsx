import { useCallback, useEffect, useRef, useState, type DragEvent } from "react";
import { api, backupFileUrl, listen } from "../api/client";
import type { BackupCheck, BackupDamage, BackupJob, BackupPart, BackupResult, BackupState, BackupSummary } from "../api/types";
import { useStore } from "../store";
import { Button, Segmented } from "../ui/ui";
import { backupFromEvent } from "./backup-events";
import { errorText, formatBytes } from "./format";
import "./backup.css";

const LAST_KEY = "recast.backupLast";
const PARTS: { id: BackupPart; emoji: string; label: string }[] = [
  { id: "facesets", emoji: "🗂️", label: "Face sets" },
  { id: "presets", emoji: "🎛️", label: "Presets" },
  { id: "settings", emoji: "⚙️", label: "Settings" },
  { id: "projects", emoji: "🎬", label: "Projects" },
];
const STATE_TEXT: Record<BackupState, string> = {
  new: "New here", same: "Same as here", newer: "Newer than here", older: "Older than here", different: "Different from here",
};
type Existing = "keep" | "replace" | "both";
const EXISTING: { value: Existing; label: string; emoji: string; hint: string }[] = [
  { value: "keep", label: "Keep here", emoji: "✋", hint: "Things that are already here stay as they are." },
  { value: "replace", label: "Take from file", emoji: "♻️", hint: "The copy here is swapped for the one in the file." },
  { value: "both", label: "Keep both", emoji: "👯", hint: "Each face set, preset and project from the file is added as a second copy, named (backup). There cannot be two sets of settings, so the settings from the file are simply taken over." },
];

const keyOf = (part: BackupPart, id: string) => `${part}:${id}`;
const countText = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;
const readLast = () => {
  try {
    const value = Number(localStorage.getItem(LAST_KEY));
    return value > 0 ? value : null;
  } catch { return null; }
};
const download = (id: string) => {
  const link = document.createElement("a");
  link.href = backupFileUrl(id);
  link.download = "";
  document.body.append(link);
  link.click();
  link.remove();
};

type Row = { key: string; name: string; detail: string };

/** Outlive the Settings page: backups asked for here and not yet saved, and those already saved. */
const asked = new Set<string>(), fetched = new Set<string>();

/** The things of one part, as rows for the page. Settings are one row without an id. */
function rowsOf(check: BackupCheck, part: BackupPart): Row[] {
  if (part === "settings") {
    const { found, state, output_here: here } = check.parts.settings;
    if (!found || check.parts.settings.damaged.length) return [];
    const note = here ? "" : " · the output folder is not on this computer, so the one here is kept";
    return [{ key: keyOf(part, "all"), name: "Settings from the file", detail: `${state === "same" ? "Same as here" : "Different from here"}${note}` }];
  }
  if (part === "facesets") {
    return check.parts.facesets.items.map((item) => ({
      key: keyOf(part, item.id), name: item.name,
      detail: `${countText(item.pictures, "picture", "pictures")} · ${formatBytes(item.bytes)} · ${STATE_TEXT[item.state]}`,
    }));
  }
  if (part === "presets") {
    return check.parts.presets.items.map((item) => ({ key: keyOf(part, item.id), name: `${item.emoji} ${item.name}`, detail: STATE_TEXT[item.state] }));
  }
  return check.parts.projects.items.map((item) => ({ key: keyOf(part, item.id), name: item.name, detail: `${formatBytes(item.bytes)} · ${STATE_TEXT[item.state]}` }));
}

function damagedOf(check: BackupCheck, part: BackupPart): BackupDamage[] {
  return check.parts[part].damaged;
}

function defaults(check: BackupCheck) {
  const picked = Object.fromEntries(PARTS.map((part) => [part.id, rowsOf(check, part.id).length > 0])) as Record<BackupPart, boolean>;
  const chosen = new Set(PARTS.flatMap((part) => rowsOf(check, part.id).map((row) => row.key)));
  return { picked, chosen };
}

export function BackupSection() {
  const toast = useStore((s) => s.toast);
  const [summary, setSummary] = useState<BackupSummary | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [makeParts, setMakeParts] = useState<Record<BackupPart, boolean>>({ facesets: true, presets: true, settings: true, projects: true });
  const [job, setJob] = useState<BackupJob | null>(null);
  const [starting, setStarting] = useState(false);
  const [lastMade, setLastMade] = useState<number | null>(readLast);
  const [check, setCheck] = useState<BackupCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [restoreParts, setRestoreParts] = useState<Record<BackupPart, boolean>>({ facesets: false, presets: false, settings: false, projects: false });
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [existing, setExisting] = useState<Existing>("keep");
  const [restoring, setRestoring] = useState(false);
  const [result, setResult] = useState<BackupResult | null>(null);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const backupSeq = useRef(0);
  const mounted = useRef(true);
  const restoreBusy = useRef(false);

  const loadSummary = useCallback(async () => {
    try {
      const next = await api.backupSummary();
      if (!mounted.current) return;
      setSummary(next);
      setSummaryError(null);
    } catch (error) {
      if (mounted.current) setSummaryError(errorText(error));
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void loadSummary();
    const mountSeq = backupSeq.current;
    api.currentBackup().then((current) => {
      if (mounted.current && current && backupSeq.current === mountSeq) setJob(current);
    }, () => undefined);
    const stop = listen((event) => {
      const backup = backupFromEvent(event);
      if (backup === undefined) return;
      backupSeq.current += 1;
      setJob(backup);
      // A `hello` repeats the last backup: save it then only if it was asked for here and is still unsaved.
      if (backup?.state === "ready" && !fetched.has(backup.id) && (event.type === "backup" || asked.has(backup.id))) {
        fetched.add(backup.id);
        const made = Date.now();
        try { localStorage.setItem(LAST_KEY, String(made)); } catch { /* private windows may deny storage */ }
        setLastMade(made);
        download(backup.id);
        toast("Your backup is ready and downloads now 💾", "success");
        void loadSummary();
      }
    }, () => undefined);
    return () => { mounted.current = false; stop(); };
  }, [loadSummary, toast]);

  const making = job?.kind === "make" && job.state === "making";
  const pickedMake = PARTS.filter((part) => makeParts[part.id]).map((part) => part.id);

  const startBackup = async () => {
    setStarting(true);
    try {
      const started = await api.makeBackup(pickedMake);
      asked.add(started.id);
      backupSeq.current += 1;
      // A quick backup can be reported ready before this answer arrives.
      setJob((known) => (known?.id === started.id && known.state !== "making" ? known : started));
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      setStarting(false);
    }
  };

  const stopBackup = async () => {
    if (!job) return;
    try {
      await api.dropBackup(job.id);
    } catch (error) {
      toast(errorText(error), "error");
    }
  };

  // What the file holds appears below the buttons: bring it into view once.
  const checkBox = useRef<HTMLDivElement>(null);
  const checkingRef = useRef(false);
  // Braces: newer browsers return a promise here, which React would take for the clean-up and crash on.
  useEffect(() => { checkBox.current?.scrollIntoView({ block: "start" }); }, [check?.id]);

  const forgetCheck = async (id: string) => {
    await api.dropBackup(id).catch(() => undefined);
  };

  const openFile = async (file: File) => {
    // One file is checked at a time: a ref guard closes the window before React commits `checking`, and never interrupts a restore.
    if (checkingRef.current || restoreBusy.current) return;
    checkingRef.current = true;
    try {
      setChecking(true);
      setCheckError(null);
      if (check) await forgetCheck(check.id);
      setCheck(null);
      setResult(null);
      const answer = await api.checkBackup(file);
      if (!mounted.current) {
        void forgetCheck(answer.id);
        return;
      }
      const { picked, chosen: all } = defaults(answer);
      setCheck(answer);
      setRestoreParts(picked);
      setChosen(all);
      setExisting("keep");
    } catch (error) {
      if (mounted.current) setCheckError(errorText(error));
    } finally {
      checkingRef.current = false;
      if (mounted.current) setChecking(false);
    }
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    if (restoreBusy.current) return;
    const file = event.dataTransfer.files[0];
    if (file) void openFile(file);
  };

  const closeCheck = async () => {
    if (check) await forgetCheck(check.id);
    setCheck(null);
    setResult(null);
    setCheckError(null);
  };

  const toggleChosen = (key: string) => {
    setChosen((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const bringBack = async () => {
    if (!check || restoreBusy.current) return;
    restoreBusy.current = true;
    const wanted = PARTS.map((part) => part.id).filter((id) => restoreParts[id]);
    const wantedSet = new Set<BackupPart>(wanted);
    const only = [...chosen]
      .filter((key) => {
        const sep = key.indexOf(":");
        if (sep < 0) return false;
        const part = key.slice(0, sep) as BackupPart;
        return part !== "settings" && wantedSet.has(part);
      })
      .map((key) => key.slice(key.indexOf(":") + 1));
    setRestoring(true);
    let answer: BackupResult;
    try {
      answer = await api.restoreBackup(check.id, { parts: wanted, existing, only });
    } catch (error) {
      restoreBusy.current = false;
      if (mounted.current) setRestoring(false);
      toast(errorText(error), "error");
      return;
    }
    if (mounted.current) {
      setResult(answer);
      setCheck(null);
    }
    // The restore already succeeded: refresh store slices best-effort so a refresh error never disguises success.
    const previousOutputDir = useStore.getState().settings?.output_dir;
    const refreshTasks: Promise<unknown>[] = [
      useStore.getState().loadFacesets(),
      api.presets().then((presets) => useStore.setState({ presets })),
      api.settings().then(async (settings) => {
        useStore.setState({ settings });
        if (wantedSet.has("settings") && settings.output_dir !== previousOutputDir) {
          const results = await api.results();
          useStore.setState({ results, viewing: null });
        }
      }),
    ];
    if (wantedSet.has("projects")) {
      refreshTasks.push(api.projects().then((projects) => useStore.setState({ projects })));
    }
    const settled = await Promise.allSettled(refreshTasks);
    if (settled.some((item) => item.status === "rejected")) {
      toast("Restore finished, but some lists could not refresh. Reload the page if needed.", "info");
    }
    void loadSummary();
    restoreBusy.current = false;
    if (mounted.current) setRestoring(false);
  };

  const anyToBringBack = check ? PARTS.some((part) => restoreParts[part.id] && rowsOf(check, part.id).some((row) => chosen.has(row.key))) : false;

  return (
    <section className="set-section bk" aria-labelledby="set-h-backup">
      <header className="set-section-head">
        <h2 id="set-h-backup"><span aria-hidden>💾</span> Backup</h2>
        <p>Keep your face sets, presets, settings and projects in one file. Bring that file back here, or on another computer.</p>
      </header>
      <p className="set-warn" role="note"><span aria-hidden>⚠️</span><span>Backup files are not encrypted. A backup can include face photos and project data; store it somewhere private.</span></p>

      <div className="set-block">
        <h3 className="set-h3">Make a backup</h3>
        <fieldset className="bk-parts">
          <legend className="set-label">What to keep</legend>
          {PARTS.map((part) => {
            const count = summary?.parts[part.id];
            const size = count ? formatBytes(count.bytes) : "";
            const text = part.id === "settings" ? size : count ? `${countText(count.count, part.id === "facesets" ? "set" : "item", part.id === "facesets" ? "sets" : "items")} · ${size}` : "";
            return (
              <label key={part.id} className="bk-check">
                <input type="checkbox" checked={makeParts[part.id]} disabled={making || starting}
                  onChange={(event) => setMakeParts({ ...makeParts, [part.id]: event.target.checked })} />
                <span><span aria-hidden>{part.emoji}</span> {part.label}</span>
                <small>{text}</small>
              </label>
            );
          })}
        </fieldset>
        {summaryError && (
          <p className="set-error" role="alert">
            <span aria-hidden>⚠️</span> <span>{summaryError}</span>
            <Button look="ghost" emoji="🔄" onClick={() => void loadSummary()}>Try again</Button>
          </p>
        )}
        {summary && <p className="set-hint">Free space here: {formatBytes(summary.free)}.</p>}

        {making && job ? (
          <div className="bk-progress" role="status">
            <div className="bk-bar" role="progressbar" aria-label="Making the backup" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(job.progress * 100)}>
              <span style={{ width: `${Math.round(job.progress * 100)}%` }} />
            </div>
            <p className="set-hint">Making the backup… {Math.round(job.progress * 100)} %</p>
            <div className="set-actions">
              <Button emoji="⏹️" onClick={() => void stopBackup()}>Stop</Button>
            </div>
          </div>
        ) : (
          <div className="set-actions">
            <Button look="solid" emoji="💾" disabled={starting || !pickedMake.length || !summary} onClick={() => void startBackup()}>
              {starting ? "Starting…" : "Make a backup"}
            </Button>
          </div>
        )}
        {job && !making && (
          <p className={job.state === "ready" ? "set-note" : "set-warn"} role="status">
            <span aria-hidden>{job.state === "ready" ? "✅" : "⚠️"}</span>{" "}
            <span>{job.message}{job.state === "ready" && " "}</span>
            {job.state === "ready" && <a className="bk-link" href={backupFileUrl(job.id)} download>Download again</a>}
          </p>
        )}
        <p className="set-hint">
          {lastMade ? `Last backup made here: ${new Date(lastMade).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}`
            : "No backup has been made from this computer yet."}
        </p>
      </div>

      <div className="set-block">
        <h3 className="set-h3">Restore a backup</h3>
        <p className="set-hint">Choose a file that ends in .recast. Nothing changes until you press the button below. The file is read first.</p>
        <div className="set-actions">
          <Button emoji="📂" disabled={checking || restoring} onClick={() => fileInput.current?.click()}>Choose a .recast file</Button>
          <input ref={fileInput} type="file" accept=".recast" className="set-sr" tabIndex={-1} aria-hidden
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void openFile(file);
            }} />
        </div>
        <div className="bk-drop" data-over={dragging || undefined} onDragOver={(event) => { if (restoreBusy.current) return; event.preventDefault(); setDragging(true); }}
          onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }} onDrop={onDrop}>
          <span aria-hidden>📥</span> Or drop a .recast file here
        </div>

        {checking && <p className="set-note" role="status"><span aria-hidden>⏳</span> Looking inside the file. A big one can take a while.</p>}
        {checkError && (
          <p className="set-error" role="alert"><span aria-hidden>⚠️</span> <span>{checkError}</span>
            <Button look="ghost" emoji="✋" onClick={() => setCheckError(null)}>Close</Button>
          </p>
        )}

        {check && (
          <div className="bk-check-box" ref={checkBox}>
            <h4 className="set-h3"><span aria-hidden>📦</span> What is inside {check.file}</h4>
            <p className="set-hint">
              {check.created ? `Made ${new Date(check.created * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}` : "Made"}
              {check.app ? ` with Recast ${check.app}` : ""}. Tick what you want to bring back.
            </p>
            {PARTS.map((part) => {
              const rows = rowsOf(check, part.id);
              const damaged = damagedOf(check, part.id);
              const isSettings = part.id === "settings";
              return (
                <fieldset key={part.id} className="bk-part">
                  <legend>
                    <label className="bk-check">
                      <input type="checkbox" checked={restoreParts[part.id]} disabled={!rows.length || restoring}
                        onChange={(event) => setRestoreParts({ ...restoreParts, [part.id]: event.target.checked })} />
                      <span><span aria-hidden>{part.emoji}</span> {part.label}</span>
                    </label>
                  </legend>
                  {!rows.length && !damaged.length && <p className="set-hint">This file has no {part.label.toLowerCase()}.</p>}
                  {rows.map((row) => (
                    <label key={row.key} className="bk-row">
                      <input type="checkbox" checked={chosen.has(row.key)} disabled={!restoreParts[part.id] || restoring}
                        onChange={() => toggleChosen(row.key)} />
                      <span><strong>{row.name}</strong><small>{row.detail}</small></span>
                    </label>
                  ))}
                  {damaged.map((item) => (
                    <p key={item.name} className="set-warn" role="note"><span aria-hidden>⚠️</span> <span>{isSettings ? "" : `${item.name}: `}{item.why}</span></p>
                  ))}
                </fieldset>
              );
            })}

            <div className="bk-existing">
              <Segmented<Existing> label="If something is already here" value={existing} options={EXISTING} onChange={setExisting} />
              <p className="set-hint">{EXISTING.find((option) => option.value === existing)?.hint}</p>
            </div>

            <div className="set-actions">
              <Button look="solid" emoji="♻️" disabled={restoring || !anyToBringBack} onClick={() => void bringBack()}>
                {restoring ? "Bringing back…" : "Bring back the chosen parts"}
              </Button>
              <Button look="ghost" emoji="✋" disabled={restoring} onClick={() => void closeCheck()}>Close without bringing back</Button>
            </div>
          </div>
        )}

        {result && <ResultView result={result} onClose={() => setResult(null)} />}
      </div>
    </section>
  );
}

const RESULT_LABELS: Record<BackupPart, string> = { facesets: "Face sets", presets: "Presets", settings: "Settings", projects: "Projects" };

function ResultView({ result, onClose }: { result: BackupResult; onClose: () => void }) {
  const parts = Object.entries(result.parts) as [BackupPart, NonNullable<BackupResult["parts"][BackupPart]>][];
  return (
    <div className="bk-result" role="status" aria-label="Result of the restore">
      <h4 className="set-h3"><span aria-hidden>✅</span> Done</h4>
      {parts.map(([part, outcome]) => (
        <div key={part} className="bk-result-part">
          <strong><span aria-hidden>{PARTS.find((item) => item.id === part)?.emoji}</span> {RESULT_LABELS[part]}</strong>
          <p className="set-hint">
            {outcome.added.length} added · {outcome.replaced.length} replaced · {outcome.skipped.length} kept as they were · {outcome.damaged.length} could not be used
          </p>
          {outcome.added.length > 0 && <p className="bk-names"><b>Added:</b> {outcome.added.join(", ")}</p>}
          {outcome.replaced.length > 0 && <p className="bk-names"><b>Replaced:</b> {outcome.replaced.join(", ")}</p>}
          {outcome.skipped.length > 0 && <p className="bk-names"><b>Kept as they were:</b> {outcome.skipped.join(", ")}</p>}
          {outcome.damaged.map((item) => (
            <p key={item.name} className="set-warn"><span aria-hidden>⚠️</span> <span>{item.name}: {item.why}</span></p>
          ))}
        </div>
      ))}
      {result.notes.map((note) => <p key={note} className="set-hint">📌 {note}</p>)}
      <div className="set-actions">
        <Button look="ghost" emoji="✋" onClick={onClose}>Hide this</Button>
      </div>
    </div>
  );
}
