import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api/client";
import { Button } from "../ui/ui";
import { bridge } from "./bridge";
import { suggestPhoneName } from "./format";

/** An Android phone that shows this page in its browser, not in the app. */
const onAndroid = typeof navigator !== "undefined" && /Android/i.test(navigator.userAgent) && !bridge();

export type PairSeed = { code: string; fp: string };

/** Read `#code=…&fp=…` from the address and wipe the secret from the bar right away. */
export function takePairHash(): PairSeed {
  if (typeof window === "undefined") return { code: "", fp: "" };
  const raw = window.location.hash.startsWith("#") ? window.location.hash.slice(1) : "";
  if (!raw) return { code: "", fp: "" };
  const params = new URLSearchParams(raw);
  const code = cleanCode(params.get("code") ?? "");
  const fp = (params.get("fp") ?? "").trim();
  if (params.has("code") || params.has("fp")) {
    const clean = `${window.location.pathname}${window.location.search}`;
    window.history.replaceState(null, "", clean);
  }
  return { code, fp };
}

function cleanCode(value: string): string {
  return value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 8);
}

/** Words for the person, by what the computer answered. The raw message of the server is never shown. */
export function pairErrorMessage(error: unknown): string {
  const fallback = "Pairing didn't work. Make a new code in Settings → Phone on your computer and try again.";
  if (!(error instanceof ApiError)) return "Could not connect. Check the code and try again.";
  switch (error.status) {
    case 0: return "Cannot reach your computer. Make sure both are on the same Wi-Fi and Recast is running.";
    case 429: return "Too many tries. Wait a minute, then try again.";
    case 410: return "That code has expired. Make a new code in Settings → Phone.";
    case 409: return "Phone access is off or already at its 20-phone limit.";
    case 403: return "Your computer refused this connection. Open Recast with the QR code or address shown in Settings → Phone, on the same Wi-Fi.";
    case 503: return "Phone access is off. Turn it on in Settings → Phone on your computer.";
    case 400: case 401: case 404:
      return "That code isn't valid. It may have expired. Check the 8 characters on your computer, or make a new code in Settings → Phone.";
    default: return fallback;
  }
}

export function PairScreen({ seed, computer, onPaired }: {
  seed: PairSeed;
  computer?: string;
  onPaired: () => void;
}) {
  const [code, setCode] = useState(seed.code);
  const [name, setName] = useState(() => suggestPhoneName());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const normalized = cleanCode(code);
  const ready = normalized.length === 8 && name.trim().length > 0 && !busy;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      await api.pair(normalized, name.trim());
      if (window.location.pathname === "/pair") {
        window.history.replaceState(null, "", "/");
      }
      onPaired();
    } catch (err) {
      setError(pairErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="ph-pair-screen">
      <div className="ph-pair-card">
        <div className="ph-pair-brand">
          <span className="ph-pair-logo" aria-hidden>🎭</span>
          <h1>Recast</h1>
          <p>{computer ? `Connect to ${computer}` : "Connect this phone to your computer"}</p>
        </div>

        {onAndroid && (
          <div className="ph-pair-app">
            <a className="btn btn-soft" href="/recast.apk" download="recast.apk"><span aria-hidden>📲</span> Get the Android app</a>
            <small>It takes files from other apps and tells you when a swap is done. Install it, then scan the code again
              from inside the app. Or stay in the browser and connect below.</small>
          </div>
        )}

        <form className="ph-pair-form" onSubmit={(e) => void submit(e)}>
          <div className="ph-field">
            <label htmlFor="ph-pair-name">Name for this phone</label>
            <input
              id="ph-pair-name"
              type="text"
              className="ph-input"
              value={name}
              maxLength={40}
              placeholder="My phone"
              autoComplete="off"
              onChange={(e) => setName(e.target.value)}
            />
          </div>

          <div className="ph-field">
            <label htmlFor="ph-pair-code">8-character pairing code</label>
            <input
              id="ph-pair-code"
              type="text"
              className="ph-input ph-code-input"
              value={code}
              maxLength={12}
              placeholder="ABCD1234"
              autoCapitalize="characters"
              autoCorrect="off"
              autoComplete="one-time-code"
              spellCheck={false}
              inputMode="text"
              aria-describedby="ph-pair-hint"
              onChange={(e) => {
                setCode(cleanCode(e.target.value));
                if (error) setError(null);
              }}
            />
            <small id="ph-pair-hint" className="ph-hint">
              {seed.code
                ? "Code filled in from your QR link. Just tap Connect."
                : "On your computer, open Settings → Phone to get a code or scan the QR code."}
            </small>
          </div>

          {seed.fp && (
            <div className="ph-fp">
              <span>Computer fingerprint</span>
              <code className="mono">{seed.fp}</code>
            </div>
          )}

          {error && (
            <div className="ph-alert ph-alert-bad" role="alert">
              <span aria-hidden>⚠️</span>
              <span>{error}</span>
            </div>
          )}

          <Button type="submit" look="solid" className="ph-pair-btn" disabled={!ready} emoji={busy ? "⏳" : "🔗"}>
            {busy ? "Connecting…" : "Connect phone"}
          </Button>
        </form>
      </div>
    </main>
  );
}
