import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type { TerminalLogFile } from "../api/types";
import { errorText, formatBytes } from "../settings/format";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { useLiveLines } from "./Live";
import { LogLines, type ShownLine } from "./LogLines";
import { useTerminal } from "./store";
import { cleanLine, levels } from "./text";

const LIVE = "live";            // what the server prints now, instead of a file
const TAIL = 2000, WHOLE = 10_000;   // lines on the page and in a download, which is the most the server gives
const FOLLOW = 4000;
const ABOUT: Record<string, string> = {
  "details.log": "Everything left out of the picture",
  "setup.log": "Installing and updating",
  "desktop-backend.log": "This start of the app",
  "desktop-backend.previous.log": "The start before this one",
};

export function Logs() {
  const live = useLiveLines(), toast = useStore((s) => s.toast), connected = useStore((s) => s.connected);
  const watch = useTerminal((s) => s.watch);
  const [files, setFiles] = useState<TerminalLogFile[] | null>(null);
  const [name, setName] = useState(LIVE);
  const [loaded, setLoaded] = useState<{ name: string; lines: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState(""), [problems, setProblems] = useState(false);
  const wanted = useRef(name);
  wanted.current = name;
  const reqSeq = useRef(0);
  useEffect(() => watch(), [watch]);

  const load = useCallback(async () => {
    const seq = ++reqSeq.current;
    try {
      const [list, log] = await Promise.all([api.terminalLogs(), name === LIVE ? null : api.terminalLog(name, TAIL)]);
      if (wanted.current !== name || seq !== reqSeq.current) return;
      setFiles(list.files);
      setError(null);
      // The same lines again are not a reason to draw thousands of them anew.
      if (log) setLoaded((old) => (old?.name === name && old.lines.length === log.lines.length && old.lines.at(-1) === log.lines.at(-1) && old.lines[0] === log.lines[0]
        ? old : { name, lines: log.lines }));
    } catch (caught) {
      if (wanted.current === name && seq === reqSeq.current) setError(errorText(caught));
    }
  }, [name]);
  useEffect(() => {
    if (!connected) return;
    void load();
    const timer = window.setInterval(() => { if (!document.hidden) void load(); }, FOLLOW);
    return () => { reqSeq.current += 1; window.clearInterval(timer); };
  }, [load, connected]);

  const fromFile = useMemo<ShownLine[]>(() => {
    const texts = (loaded?.lines ?? []).map(cleanLine), level = levels(texts);
    return texts.map((text, index) => ({ id: index, text, level: level[index] }));
  }, [loaded]);
  const all = name === LIVE ? live : loaded?.name === name ? fromFile : null;
  const count = all?.filter((line) => line.level !== "plain").length ?? 0;
  const low = query.trim().toLowerCase();
  const shown = useMemo(() => (all ?? []).filter((line) => (!problems || line.level !== "plain") && (!low || line.text.toLowerCase().includes(low))), [all, problems, low]);
  const plain = (lines: ShownLine[]) => lines.map((line) => (line.at ? `${line.at}  ${line.text}` : line.text)).join("\n");

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(plain(shown));
      toast(`Copied ${shown.length} ${shown.length === 1 ? "line" : "lines"}`, "success");
    } catch { toast("The browser did not allow copying. Use Download instead.", "error"); }
  };
  const download = async () => {
    let text = plain(all ?? []);
    if (name !== LIVE) {
      // More than the page shows, when the server gives it.
      try { text = (await api.terminalLog(name, WHOLE)).lines.map(cleanLine).join("\n"); } catch { /* what is on the page */ }
    }
    const url = URL.createObjectURL(new Blob([`${text}\n`], { type: "text/plain" })), link = document.createElement("a");
    link.href = url;
    link.download = name === LIVE ? "recast-output.log" : name;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
  };

  return (
    <div className="term-logs">
      <div className="term-tools">
        <label className="term-field">
          <span>Log</span>
          <select value={name} onChange={(event) => { setName(event.target.value); setError(null); }}>
            <option value={LIVE}>Live output</option>
            {files?.map((file) => <option key={file.name} value={file.name}>{file.name} ({formatBytes(file.size)})</option>)}
            {name !== LIVE && !files?.some((file) => file.name === name) && <option value={name}>{name}</option>}
          </select>
        </label>
        <label className="term-field term-search">
          <span>Search</span>
          <input type="search" value={query} placeholder="Find in this log" onChange={(event) => setQuery(event.target.value)} />
        </label>
        <button type="button" className="btn btn-soft" aria-pressed={problems} data-on={problems || undefined} onClick={() => setProblems(!problems)}>
          <span>Problems only{count > 0 ? ` (${count})` : ""}</span>
        </button>
        <Button disabled={!shown.length} onClick={() => void copy()}>Copy</Button>
        <Button disabled={!all?.length} onClick={() => void download()}>Download</Button>
      </div>
      {error && <p className="term-problem" role="alert">{error}</p>}
      <LogLines key={name} lines={shown} query={query.trim()} label={name === LIVE ? "Live output" : name}
        empty={!all ? (error ? "This log could not be read." : "Reading the log…") : all.length ? "No line matches." : "This log is empty."} />
      <p className="term-foot">
        {name === LIVE ? "What Recast prints right now" : ABOUT[name] ?? name}
        {all && all.length > 0 && ` · ${shown.length === all.length ? `${all.length} lines` : `${shown.length} of ${all.length} lines`}`}
        {name !== LIVE && all && all.length >= TAIL && " · the newest ones; Download has more"}
      </p>
    </div>
  );
}
