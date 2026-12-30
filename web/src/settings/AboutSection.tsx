import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { About } from "../api/types";
import { Button } from "../ui/ui";
import { commitTime, errorText } from "./format";

function providerWord(provider: string | null): string {
  if (!provider) return "Not reported yet";
  if (provider === "CUDA") return "Graphics card (CUDA)";
  if (provider === "CPU") return "Processor (CPU)";
  return provider;
}

export function AboutSection() {
  const [about, setAbout] = useState<About | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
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
