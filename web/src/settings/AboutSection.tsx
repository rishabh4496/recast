import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { About, UpdateStatus } from "../api/types";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { commitTime, errorText, formatBytes } from "./format";
import "./about.css";

function providerWord(provider: string | null): string {
  if (!provider) return "Not reported yet";
  if (provider === "CUDA") return "Graphics card (CUDA)";
  if (provider === "CPU") return "Processor (CPU)";
  return provider;
}

export function AboutSection() {
  const toast = useStore((s) => s.toast);
  const [about, setAbout] = useState<About | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [updates, setUpdates] = useState<UpdateStatus | null>(null);
  const [updateError, setUpdateError] = useState<string | null>(null);
  const [updateBusy, setUpdateBusy] = useState(false);
  const [token, setToken] = useState("");
  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setAbout(await api.about());
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const loadUpdates = useCallback(async (check = false) => {
    setUpdateError(null);
    try {
      const status = check ? await api.checkUpdates() : await api.updates();
      setUpdates(status);
      return status;
    } catch (caught) {
      setUpdateError(errorText(caught));
      return null;
    }
  }, []);
  useEffect(() => {
    void (async () => {
      const status = await loadUpdates();
      if (status?.configured) await loadUpdates(true);
    })();
  }, [loadUpdates]);
  useEffect(() => {
    if (updates?.download.state !== "downloading") return;
    const timer = window.setInterval(() => { void loadUpdates(); }, 1000);
    return () => window.clearInterval(timer);
  }, [loadUpdates, updates?.download.state]);

  const saveToken = async () => {
    if (updateBusy || !token.trim()) return;
    setUpdateBusy(true);
    setUpdateError(null);
    try {
      const status = await api.saveUpdateToken(token.trim());
      setUpdates(status);
      setToken("");
      toast("GitHub update access saved for this Windows account", "success");
    } catch (caught) {
      setUpdateError(errorText(caught));
    } finally {
      setUpdateBusy(false);
    }
  };
  const removeToken = async () => {
    setUpdateBusy(true);
    setUpdateError(null);
    try {
      setUpdates(await api.deleteUpdateToken());
      toast("GitHub update access removed");
    } catch (caught) {
      setUpdateError(errorText(caught));
    } finally {
      setUpdateBusy(false);
    }
  };
  const downloadUpdate = async () => {
    setUpdateBusy(true);
    setUpdateError(null);
    try {
      setUpdates(await api.downloadUpdate());
    } catch (caught) {
      setUpdateError(errorText(caught));
    } finally {
      setUpdateBusy(false);
    }
  };
  const installUpdate = async () => {
    setUpdateBusy(true);
    setUpdateError(null);
    try {
      await api.installUpdate();
      toast("The verified Recast installer is opening. Follow its prompts to finish the update.", "success");
    } catch (caught) {
      setUpdateError(errorText(caught));
    } finally {
      setUpdateBusy(false);
    }
  };

  const versions = about ? [
    { emoji: "🎭", label: "Recast", value: about.version },
    { emoji: "🔖", label: "Commit", value: about.commit ? `${about.commit.title} (${about.commit.hash})` : "Not known" },
    { emoji: "🕒", label: "Committed", value: about.commit ? commitTime(about.commit.date) : "Not known" },
    { emoji: "🐍", label: "Python", value: about.python },
    { emoji: "🔥", label: "PyTorch", value: about.torch ?? "Not installed" },
    { emoji: "⚙️", label: "ONNX Runtime", value: about.onnxruntime ?? "Not installed" },
    { emoji: "⚡", label: "Makes swaps with", value: providerWord(about.provider) },
  ] : [];

  return (
    <section className="set-section" aria-labelledby="set-h-about">
      <header className="set-section-head">
        <h2 id="set-h-about"><span aria-hidden>ℹ️</span> About</h2>
        <p>Which version of Recast is running, and the promises that come with it.</p>
      </header>

      <div className="set-block">
        <div className="set-block-head">
          <h3 className="set-h3">Versions</h3>
          <Button look="ghost" emoji={loading ? "⏳" : "🔄"} disabled={loading} onClick={() => void load()}>{loading ? "Reading…" : "Check again"}</Button>
        </div>
        {error && (
          <p className="set-error" role="alert">
            <span aria-hidden>⚠️</span> <span>{error}</span>
            <Button look="ghost" emoji="🔄" disabled={loading} onClick={() => void load()}>Try again</Button>
          </p>
        )}
        {about ? (
          <dl className="set-rows">
            {versions.map((row) => (
              <div key={row.label} className="set-row">
                <dt><span aria-hidden>{row.emoji}</span> {row.label}</dt>
                <dd className="mono">{row.value}</dd>
              </div>
            ))}
          </dl>
        ) : !error && <p className="set-note" role="status"><span aria-hidden>⏳</span> Reading versions from the engine…</p>}
      </div>

      <div className="set-block" aria-labelledby="set-h-updates">
        <div className="set-block-head">
          <div>
            <h3 id="set-h-updates" className="set-h3">Updates</h3>
            <p className="set-hint">Check GitHub for stable Windows updates. Downloads are verified with the SHA-256 digest published by GitHub.</p>
          </div>
          <Button look="ghost" emoji={updateBusy ? "⏳" : "🔄"} disabled={updateBusy} onClick={() => void loadUpdates(true)}>
            Check for updates
          </Button>
        </div>

        {updateError && <p className="set-error" role="alert">⚠️ {updateError}</p>}
        {!updates?.configured ? (
          <div className="set-card set-about update-credential">
            <label htmlFor="recast-github-token" className="set-h3">Connect this device to private GitHub releases</label>
            <p>Recast’s GitHub repository is private, so each Windows account using Recast needs a fine-grained GitHub token with read-only Contents access to <span className="mono">rishabh4496/recast</span>. The token is encrypted for your Windows account on this PC and is never included in the app or sent to other devices.</p>
            <div className="update-token-row">
              <input id="recast-github-token" className="set-input" type="password" value={token} autoComplete="off" spellCheck={false}
                placeholder="Paste a read-only GitHub token" onChange={(event) => setToken(event.target.value)} />
              <Button disabled={updateBusy || token.trim().length < 20} onClick={() => void saveToken()}>
                {updateBusy ? "Checking…" : "Save and check"}
              </Button>
            </div>
          </div>
        ) : (
          <div className="set-card set-about">
            <div className="set-block-head">
              <p className="set-note" role="status">Update access is stored encrypted for this Windows account.</p>
              <Button look="ghost" disabled={updateBusy} onClick={() => void removeToken()}>Remove access</Button>
            </div>
            {updates.update ? (
              <>
                <h4 className="set-h3">Recast {updates.update.version} is available</h4>
                <p>{updates.update.method === "patch" ? "A compatible patch" : "The full installer"} · {formatBytes(updates.update.size)} · from <a href={updates.update.release_url} target="_blank" rel="noreferrer">GitHub Releases</a></p>
                {updates.update.notes && <p className="update-notes">{updates.update.notes}</p>}
                {updates.download.state === "downloading" && (
                  <div className="update-progress" role="status" aria-live="polite">
                    <p>Downloading {updates.download.filename ?? "installer files"}: {formatBytes(updates.download.done)} of {formatBytes(updates.download.total)}</p>
                    <progress max={Math.max(1, updates.download.total)} value={updates.download.done} />
                  </div>
                )}
                {updates.download.state === "error" && <p className="set-error" role="alert">⚠️ {updates.download.message}</p>}
                {updates.download.state === "ready" ? (
                  <Button disabled={updateBusy} onClick={() => void installUpdate()}>Install verified update</Button>
                ) : (
                  <Button disabled={updateBusy || updates.download.state === "downloading"} onClick={() => void downloadUpdate()}>
                    {updates.download.state === "downloading" ? "Downloading…" : "Download update"}
                  </Button>
                )}
                <p className="set-hint">Installing starts the Windows setup wizard. Save active work first; setup will ask before closing Recast.</p>
              </>
            ) : (
              <p className="set-note" role="status">{updates.download.message ?? "This device is up to date."}</p>
            )}
          </div>
        )}
      </div>

      <div className="set-card set-about">
        <h3 className="set-h3"><span aria-hidden>🏠</span> Local processing</h3>
        <p>Recast processes your photos and videos on this computer. It does not send them to a Recast or cloud service. If phone access is on, paired phones can reach the folders you share over your network.</p>
        <p>Internet access is used for app updates and model files. First startup and first video processing can fetch required models automatically; selecting CLIP may also download a separate base model of about 351 MB. The optional TensorRT RTX runtime has its own download and license.</p>
      </div>

      <div className="set-card set-about">
        <h3 className="set-h3"><span aria-hidden>📜</span> Licences</h3>
        <dl className="set-rows">
          <div className="set-row">
            <dt>Recast's code</dt>
            <dd>Free software under the AGPL-3.0 licence.</dd>
          </div>
          <div className="set-row">
            <dt>Engine</dt>
            <dd>Based on the engine of roop-unleashed.</dd>
          </div>
          <div className="set-row">
            <dt>Third-party model weights</dt>
            <dd>Have terms separate from Recast's code. Some are limited to non-commercial research or academic use; check the current terms for each model before using it.</dd>
          </div>
          <div className="set-row">
            <dt>InsightFace models</dt>
            <dd>Upstream distinguishes its code licence from its model terms. InSwapper licensing requests should go to InsightFace.</dd>
          </div>
          <div className="set-row">
            <dt>TensorRT RTX</dt>
            <dd>Optional proprietary NVIDIA software with separate terms. Read the <a href="https://docs.nvidia.com/deeplearning/tensorrt-rtx/latest/license.html" target="_blank" rel="noreferrer">NVIDIA TensorRT RTX licence</a>.</dd>
          </div>
        </dl>
      </div>
    </section>
  );
}
