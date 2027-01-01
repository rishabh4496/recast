import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { About, UpdateSignatureStatus } from "../api/types";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { canInstallInApp, effectiveInstallMode, formatUpdateSummary, isOnlineInstaller } from "../updates/helpers";
import { commitTime, errorText, formatBytes } from "./format";
import "./about.css";

const BLOCKED_SIGNATURE_STATUSES = new Set<UpdateSignatureStatus>([
  "invalid",
  "untrusted",
  "revoked",
  "mismatch",
  "error",
]);

function providerWord(provider: string | null): string {
  if (!provider) return "Not reported yet";
  if (provider === "CUDA") return "Graphics card (CUDA)";
  if (provider === "CPU") return "Processor (CPU)";
  return provider;
}

export function AboutSection() {
  const updates = useStore((s) => s.updateStatus);
  const updateError = useStore((s) => s.updateError);
  const updateBusy = useStore((s) => s.updateBusy);
  const updateLoading = useStore((s) => s.updateLoading);
  const loadUpdates = useStore((s) => s.loadUpdates);
  const saveUpdateToken = useStore((s) => s.saveUpdateToken);
  const deleteUpdateToken = useStore((s) => s.deleteUpdateToken);
  const startUpdateDownload = useStore((s) => s.startUpdateDownload);
  const installUpdate = useStore((s) => s.installUpdate);

  const [about, setAbout] = useState<About | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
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

  useEffect(() => {
    if (useStore.getState().updateStatus === null) {
      void loadUpdates(false);
    }
  }, [loadUpdates]);

  useEffect(() => {
    if (updates?.download.state !== "downloading") return;
    const timer = window.setInterval(() => { void loadUpdates(false, true); }, 1000);
    return () => window.clearInterval(timer);
  }, [loadUpdates, updates?.download.state]);

  const onSaveToken = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (updateBusy || token.trim().length < 20) return;
    const saved = await saveUpdateToken(token);
    if (saved) setToken("");
  };

  const installMode = effectiveInstallMode(updates);
  const isPinokio = installMode === "pinokio";
  const isPortable = installMode === "portable";
  const inAppInstall = canInstallInApp(updates);
  const checkDisabled = updateBusy || updateLoading || !updates || !updates.configured;
  const checkHint = updates && !updates.configured && !isPinokio
    ? "Save a read-only GitHub token first to check for updates."
    : undefined;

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
            <p className="set-hint">
              {updates === null
                ? "Checking how this copy of Recast receives updates."
                : isPinokio
                  ? "This copy is managed by Pinokio or a source checkout."
                  : isPortable
                    ? "Check GitHub for new portable releases."
                    : "Check GitHub for stable Windows updates. Downloads are verified with the SHA-256 digest published by GitHub."}
            </p>
          </div>
          {updates !== null && !isPinokio && (
            <Button look="ghost" emoji={updateBusy ? "⏳" : "🔄"} disabled={checkDisabled} title={checkHint}
              onClick={() => void loadUpdates(true)}>
              Check for updates
            </Button>
          )}
        </div>

        {updateError && (
          <p className="set-error" role="alert">
            <span aria-hidden>⚠️</span> <span>{updateError}</span>
            {updates === null && (
              <Button look="ghost" emoji="🔄" disabled={updateLoading} onClick={() => void loadUpdates(false)}>Try again</Button>
            )}
          </p>
        )}

        {updates === null ? (
          !updateError && <p className="set-note" role="status"><span aria-hidden>⏳</span> Checking update status…</p>
        ) : isPinokio ? (
          <div className="set-card set-about">
            <p className="set-note" role="status">
              <span aria-hidden>📦</span>
              <span>This copy of Recast runs in Pinokio or from a source checkout. To update, stop Recast in Pinokio and click <strong>Update</strong>.</span>
            </p>
          </div>
        ) : (
          <>
            {!updates.configured && !(isPortable && updates.update) && (
              <form className="set-card set-about update-credential" onSubmit={(event) => void onSaveToken(event)}>
                <label htmlFor="recast-github-token" className="set-h3">Connect this device to private GitHub releases</label>
                <p>
                  Recast’s GitHub repository is private, so each Windows account using Recast needs a fine-grained GitHub token with read-only Contents access to <span className="mono">rishabh4496/recast</span>. The token is encrypted for your Windows account on this PC and is never included in the app or sent to other devices.
                </p>
                {isPortable && (
                  <p className="set-hint">Portable copies update by extracting the new Portable archive from GitHub Releases.</p>
                )}
                <div className="update-token-row">
                  <input id="recast-github-token" className="set-input" type="password" value={token} autoComplete="off" spellCheck={false}
                    placeholder="Paste a read-only GitHub token" onChange={(event) => setToken(event.target.value)} />
                  <Button type="submit" disabled={updateBusy || token.trim().length < 20}>
                    {updateBusy ? "Checking…" : "Save and check"}
                  </Button>
                </div>
              </form>
            )}

            {(updates.configured || (isPortable && updates.update)) && (
              <div className="set-card set-about">
                {updates.configured && (
                  <div className="set-block-head">
                    <p className="set-note" role="status">Update access is stored encrypted for this Windows account.</p>
                    <Button look="ghost" disabled={updateBusy} onClick={() => void deleteUpdateToken()}>Remove access</Button>
                  </div>
                )}
                {updates.update ? (
                  <>
                    <h4 className="set-h3">Recast {updates.update.version} is available</h4>
                    <p>
                      {formatUpdateSummary(updates.update)} · from{" "}
                      <a href={updates.update.release_url} target="_blank" rel="noreferrer">GitHub Releases</a>
                    </p>
                    {updates.update.notes && <p className="update-notes">{updates.update.notes}</p>}
                    {inAppInstall ? (
                      <>
                        {updates.download.state === "downloading" && (
                          <div className="update-progress" role="status" aria-live="polite">
                            <p>Downloading {updates.download.filename ?? "installer files"}: {formatBytes(updates.download.done)} of {formatBytes(updates.download.total)}</p>
                            <progress max={Math.max(1, updates.download.total)} value={updates.download.done} />
                          </div>
                        )}
                        {updates.download.state === "ready" && updates.download.signature?.status === "valid" && (
                          <p
                            className="set-note update-signature update-signature-valid"
                            role="status"
                            title={updates.download.signature.thumbprint ? `Certificate SHA-256 fingerprint: ${updates.download.signature.thumbprint}` : undefined}
                          >
                            <span aria-hidden>✓</span>
                            <span>Verified signature · {updates.download.signature.publisher || "Trusted publisher"}</span>
                          </p>
                        )}
                        {updates.download.state === "ready" && updates.download.signature?.status === "unsigned" && (
                          <div className="set-note update-signature update-signature-unsigned" role="status">
                            <span aria-hidden>ℹ️</span>
                            <div className="update-signature-copy">
                              <p>Verified by GitHub SHA-256 (unsigned build)</p>
                              <p className="set-hint">Windows SmartScreen may ask you to confirm running an unsigned installer.</p>
                            </div>
                          </div>
                        )}
                        {updates.download.state === "error" && (() => {
                          const sig = updates.download.signature;
                          if (sig && BLOCKED_SIGNATURE_STATUSES.has(sig.status)) {
                            const primary = sig.message || updates.download.message || "The downloaded update could not be verified.";
                            const detail = updates.download.message && updates.download.message !== primary
                              ? updates.download.message
                              : null;
                            return (
                              <div className="set-error update-signature update-signature-blocked" role="alert">
                                <span aria-hidden>⚠️</span>
                                <div className="update-signature-copy">
                                  <p><strong>Signature verification failed</strong></p>
                                  <p>{primary}</p>
                                  {detail && <p className="set-hint">{detail}</p>}
                                </div>
                              </div>
                            );
                          }
                          return <p className="set-error" role="alert"><span aria-hidden>⚠️</span> <span>{updates.download.message}</span></p>;
                        })()}
                        <div className="update-actions">
                          {updates.download.state === "ready" ? (
                            <Button look="solid" disabled={updateBusy} onClick={() => void installUpdate()}>Install verified update</Button>
                          ) : (
                            <Button look="solid" disabled={updateBusy || updates.download.state === "downloading"} onClick={() => void startUpdateDownload()}>
                              {updates.download.state === "downloading" ? "Downloading…" : "Download update"}
                            </Button>
                          )}
                        </div>
                        <p className="set-hint">
                          {isOnlineInstaller(updates.update)
                            ? "Installing opens Recast Setup. Save active work and close Recast, then choose Update Recast there. It needs an internet connection."
                            : "Installing starts the Windows setup wizard. Save active work first; setup will ask before closing Recast."}
                        </p>
                      </>
                    ) : (
                      <>
                        <div className="update-actions">
                          <a className="btn btn-solid" href={updates.update.release_url} target="_blank" rel="noreferrer">
                            Open GitHub Releases
                          </a>
                        </div>
                        <p className="set-hint">
                          {isPortable
                            ? "Portable copies update by downloading and extracting the new Portable archive from GitHub Releases."
                            : "In-app installation is not available for this copy. Download the new release from GitHub Releases."}
                        </p>
                      </>
                    )}
                  </>
                ) : (
                  <p className="set-note" role="status">{updates.download.message ?? "This device is up to date."}</p>
                )}
              </div>
            )}
          </>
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
