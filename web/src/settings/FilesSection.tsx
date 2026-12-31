import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api } from "../api/client";
import { modelsApi } from "../api/models";
import type { Storage } from "../api/types";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { errorText, formatBytes } from "./format";

type FolderKind = "results" | "facesets" | "models";
const FOLDER_NAMES: Record<FolderKind, string> = { results: "results", facesets: "face sets", models: "models" };

/** The folder the server actually stores incoming paths as: trimmed, with quotes around it removed. */
const cleanPath = (value: string) => value.trim().replace(/^"+|"+$/g, "");

export function FilesSection() {
  const settings = useStore((s) => s.settings), changeSettings = useStore((s) => s.changeSettings);
  const results = useStore((s) => s.results), deleteResults = useStore((s) => s.deleteResults), toast = useStore((s) => s.toast);
  const modelsDir = useStore((s) => s.modelsState?.models_dir);
  const setModelsState = useStore((s) => s.setModelsState);
  const folderId = useId();
  const [folder, setFolder] = useState(settings?.output_dir ?? "");
  const [saving, setSaving] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const storage = useStorage();

  useEffect(() => { setFolder(settings?.output_dir ?? ""); }, [settings?.output_dir]);
  useEffect(() => {
    if (useStore.getState().modelsState) return;
    let active = true;
    modelsApi.list().then((data) => {
      if (active && !useStore.getState().modelsState) setModelsState(data);
    }, () => {});
    return () => { active = false; };
  }, [setModelsState]);

  const saveFolder = async (event: FormEvent) => {
    event.preventDefault();
    if (!settings || saving || pickerOpen) return;
    const wanted = cleanPath(folder);
    if (wanted === settings.output_dir) {
      if (folder !== settings.output_dir) setFolder(settings.output_dir);
      toast("That folder is already in use");
      return;
    }
    setSaving(true);
    await changeSettings({ output_dir: folder });
    setSaving(false);
    const saved = useStore.getState().settings;
    if (saved && saved.output_dir === wanted) {
      setFolder(saved.output_dir);
      toast("Saved. Results will go to that folder", "success");
    }
  };

  const useStandard = async () => {
    if (!settings || saving || pickerOpen) return;
    setSaving(true);
    await changeSettings({ output_dir: "" });
    setSaving(false);
    const saved = useStore.getState().settings;
    if (saved?.output_dir === "") toast("Results will go to the standard folder", "success");
  };

  const browseFolder = async () => {
    if (!settings || saving || pickerOpen) return;
    setPickerOpen(true);
    try {
      const answer = await api.pickOutputFolder();
      if (answer.path) {
        setFolder(answer.path);
        toast("Folder selected. Click Save to use it.", "success");
      }
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      setPickerOpen(false);
    }
  };

  const openFolder = async (what: FolderKind) => {
    try {
      await api.openFolder(what);
      toast(`Opened the ${FOLDER_NAMES[what]} folder`);
    } catch (error) {
      toast(errorText(error), "error");
    }
  };

  const deleteAll = async () => {
    setDeleting(true);
    await deleteResults();
    setDeleting(false);
    if (useStore.getState().results.length === 0) {
      setConfirming(false);
      toast("All results were deleted");
      void storage.reload();
    }
  };

  return (
    <section className="set-section" aria-labelledby="set-h-files">
      <header className="set-section-head">
        <h2 id="set-h-files"><span aria-hidden>📁</span> Files</h2>
        <p>Where finished swaps go, how much room they take, and how to tidy them up.</p>
      </header>

      <div className="set-block">
        <h3 className="set-h3">Results folder</h3>
        {settings ? (
          <form className="set-card set-stack" onSubmit={(event) => void saveFolder(event)}>
            <label className="set-label" htmlFor={folderId}><span aria-hidden>📂</span> Folder for finished swaps</label>
            <div className="set-folder-row">
              <input id={folderId} className="set-input" type="text" value={folder} spellCheck={false} autoComplete="off" placeholder="Standard folder"
                aria-describedby={`${folderId}-hint`} onChange={(event) => setFolder(event.target.value)} />
              <Button type="button" disabled={saving || pickerOpen} onClick={() => void browseFolder()}>
                {pickerOpen ? "Waiting for folder…" : "Browse"}
              </Button>
              <Button type="submit" look="solid" emoji="💾" disabled={saving || pickerOpen}>{saving ? "Saving…" : "Save"}</Button>
              <Button type="button" emoji="🏠" disabled={saving || pickerOpen || settings.output_dir === ""} onClick={() => void useStandard()}>Use the standard folder</Button>
            </div>
            <p id={`${folderId}-hint`} className="set-hint">
              Give the whole path to a folder, like D:\Videos\Recast. It is made if it does not exist yet. Leave the box empty for the standard folder.
            </p>
            <p className="set-warn" role="note"><span aria-hidden>⚠️</span><span>Choose a local folder outside Recast's data folder; the standard output folder is allowed. UNC network shares are not accepted; a mapped drive may be accepted if Windows exposes it as a local drive. Changing this folder affects new results; existing files stay where they are.</span></p>
            <p className="set-hint">Use Browse to choose a folder, then click Save to keep it for future sessions.</p>
            {pickerOpen && <p className="set-hint" role="status">The folder chooser is open on this computer. Close it to continue.</p>}
            <p className="set-current">
              <span className="set-current-label"><span aria-hidden>📌</span> In use now</span>
              <code className="mono">{settings.output_folder}</code>
            </p>
          </form>
        ) : (
          <div className="set-card set-empty" role="status">
            <p>Waiting for the engine to send the folder settings.</p>
          </div>
        )}
      </div>

      <div className="set-block">
        <h3 className="set-h3">Open a folder</h3>
        <p className="set-hint">Opens the folder in your file manager so you can look inside.</p>
        <div className="set-actions">
          <Button emoji="📂" onClick={() => void openFolder("results")}>Open results folder</Button>
          <Button emoji="🗂️" onClick={() => void openFolder("facesets")}>Open face sets folder</Button>
          <Button emoji="🧠" onClick={() => void openFolder("models")}>Open models folder</Button>
        </div>
        {modelsDir && (
          <p className="set-current">
            <span className="set-current-label"><span aria-hidden>📌</span> Models folder</span>
            <code className="mono">{modelsDir}</code>
          </p>
        )}
      </div>

      <div className="set-block">
        <div className="set-block-head">
          <h3 className="set-h3">Space on this computer</h3>
          <Button look="ghost" emoji={storage.loading ? "⏳" : "🔄"} disabled={storage.loading} onClick={() => void storage.reload()}>
            {storage.loading ? "Measuring…" : "Measure again"}
          </Button>
        </div>
        {storage.error && (
          <p className="set-error" role="alert">
            <span aria-hidden>⚠️</span> <span>{storage.error}</span>
            <Button look="ghost" emoji="🔄" disabled={storage.loading} onClick={() => void storage.reload()}>Try again</Button>
          </p>
        )}
        {storage.data ? <StorageRows data={storage.data} /> : !storage.error && <p className="set-note" role="status"><span aria-hidden>⏳</span> Measuring the folders…</p>}
      </div>

      <div className="set-block">
        <h3 className="set-h3">Delete all results</h3>
        <div className="set-card set-danger-zone">
          {confirming ? (
            <>
              <p className="set-warn" role="alert">
                <span aria-hidden>⚠️</span> <span>Delete {results.length ? `all ${results.length} ${results.length === 1 ? "result" : "results"}` : "all results"} for good? They cannot be brought back.</span>
              </p>
              <div className="set-actions">
                <Button className="set-danger-btn" emoji="🗑️" disabled={deleting} onClick={() => void deleteAll()}>{deleting ? "Deleting…" : "Delete for good"}</Button>
                <Button emoji="✋" disabled={deleting} onClick={() => setConfirming(false)}>Keep</Button>
              </div>
            </>
          ) : (
            <>
              <p className="set-hint">Removes every finished swap from the results folder. This cannot be undone.</p>
              <div className="set-actions">
                <Button className="set-danger-btn" emoji="🗑️" disabled={results.length === 0} onClick={() => setConfirming(true)}>Delete all results</Button>
                <span className="set-hint">{results.length ? `${results.length} ${results.length === 1 ? "result is" : "results are"} saved now.` : "There are no results to delete."}</span>
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}

function StorageRows({ data }: { data: Storage }) {
  const rows: { emoji: string; label: string; value: string; free?: boolean }[] = [
    { emoji: "🎬", label: "Results", value: `${data.results.count} ${data.results.count === 1 ? "file" : "files"} · ${formatBytes(data.results.bytes)}` },
    { emoji: "📥", label: "Uploads", value: `${data.uploads.count} ${data.uploads.count === 1 ? "file" : "files"} · ${formatBytes(data.uploads.bytes)}` },
    { emoji: "🗂️", label: "Face sets", value: `${data.facesets.count} ${data.facesets.count === 1 ? "set" : "sets"} · ${formatBytes(data.facesets.bytes)}` },
    { emoji: "🧠", label: "Models", value: `${data.models.count} ${data.models.count === 1 ? "file" : "files"} · ${formatBytes(data.models.bytes)}` },
    { emoji: "💽", label: "Free space", value: formatBytes(data.free), free: true },
  ];
  return (
    <dl className="set-rows">
      {rows.map((row) => (
        <div key={row.label} className={row.free ? "set-row set-row-free" : "set-row"}>
          <dt><span aria-hidden>{row.emoji}</span> {row.label}</dt>
          <dd className="mono">{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function useStorage() {
  const [data, setData] = useState<Storage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const latest = useRef(0);
  const reload = useCallback(async () => {
    const ticket = ++latest.current;
    setLoading(true);
    setError(null);
    try {
      const answer = await api.storage();
      if (ticket === latest.current) setData(answer);
    } catch (caught) {
      if (ticket === latest.current) setError(errorText(caught));
    } finally {
      if (ticket === latest.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void reload();
    return () => { latest.current++; };
  }, [reload]);
  return { data, error, loading, reload };
}
