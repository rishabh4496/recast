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
        <h3 className="set-h3"><span aria-hidden>🏠</span> Runs only on this computer</h3>
        <p>Your faces, photos, videos and finished swaps stay in folders on this computer. Recast never uploads them anywhere.</p>
        <p>The one time Recast goes on the internet is to fetch a model the first time you pick it.</p>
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
            <dt>InSwapper model</dt>
            <dd>Its weights are for non-commercial use only.</dd>
          </div>
          <div className="set-row">
            <dt>HyperSwap and AlphaFace models</dt>
            <dd>For research and personal use only.</dd>
          </div>
        </dl>
      </div>
    </section>
  );
}
