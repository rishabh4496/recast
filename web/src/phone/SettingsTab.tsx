import { useEffect, useState, type CSSProperties } from "react";
import { api } from "../api/client";
import type { ConvertProfileId, Me } from "../api/types";
import { ConverterProfileDetails } from "../convert/ConverterProfileDetails";
import { CONVERT_PROFILES } from "../convert/helpers";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { pickTheme } from "../theme/pick";
import { themes } from "../theme/themes";
import { Button, Toggle } from "../ui/ui";
import { bridge, reportDisconnected } from "./bridge";
import { ConfirmSheet } from "./ConfirmSheet";
import { PhoneTerminal } from "./PhoneTerminal";
import { showView } from "./onPhone";

type Permission = NotificationPermission | "unsupported";
const readPermission = (): Permission =>
  typeof Notification !== "undefined" ? Notification.permission : "unsupported";

export function SettingsTab({ me, onDisconnected }: {
  me: Me;
  onDisconnected: () => void;
}) {
  const themeId = useStore((s) => s.themeId);
  const calm = useStore((s) => s.calm);
  const setCalm = useStore((s) => s.setCalm);
  const prefs = useStore((s) => s.prefs);
  const setPrefs = useStore((s) => s.setPrefs);
  const connected = useStore((s) => s.connected);
  const engine = useStore((s) => s.engine);
  const gpu = useStore((s) => s.gpu);
  const toast = useStore((s) => s.toast);
  const settings = useStore((s) => s.settings);
  const changeSettings = useStore((s) => s.changeSettings);

  const [sizeDraft, setSizeDraft] = useState(prefs.textSize);
  const [permission, setPermission] = useState<Permission>(readPermission);
  // The browser can change this permission in its own settings while the page is open, so read it again when the page is back.
  useEffect(() => {
    const recheck = () => { if (!document.hidden) setPermission(readPermission()); };
    window.addEventListener("focus", recheck);
    document.addEventListener("visibilitychange", recheck);
    return () => {
      window.removeEventListener("focus", recheck);
      document.removeEventListener("visibilitychange", recheck);
    };
  }, []);
  const [unpairOpen, setUnpairOpen] = useState(false);
  const [unpairing, setUnpairing] = useState(false);
  const [openConverterInfo, setOpenConverterInfo] = useState<ConvertProfileId | null>(null);
  const defaultConverter = settings?.converter_profile ?? "a";

  const applySize = (value: number) => {
    setSizeDraft(value);
    if (value !== useStore.getState().prefs.textSize) setPrefs({ textSize: value });
  };

  const toggleNotify = async (on: boolean) => {
    if (!on) {
      setPrefs({ notify: false });
      return;
    }
    if (permission === "unsupported") {
      toast("This browser cannot show system alerts. In-page messages still work.");
      return;
    }
    if (permission === "denied") {
      toast("Notifications are blocked in your browser settings.");
      return;
    }
    if (permission === "granted") {
      setPrefs({ notify: true });
      return;
    }
    try {
      const answer = await Notification.requestPermission();
      setPermission(answer);
      setPrefs({ notify: answer === "granted" });
      if (answer === "granted") toast("Notifications turned on", "success");
    } catch {
      setPermission(readPermission());
    }
  };

  const doUnpair = async () => {
    setUnpairing(true);
    try {
      await api.unpair();
      reportDisconnected();
      onDisconnected();
    } catch (error) {
      toast(error instanceof Error ? error.message : "Could not disconnect", "error");
    } finally {
      setUnpairing(false);
    }
  };

  return (
    <div className="ph-tab-content ph-settings">
      {/* Computer Status */}
      <section className="ph-card">
        <header className="ph-card-head">
          <h2><span aria-hidden>💻</span> Your computer</h2>
          <span className={`ph-tag${connected ? " ph-tag-ok" : " ph-tag-hot"}`}>
            {connected ? "Connected" : "Offline"}
          </span>
        </header>
        <dl className="ph-meta-list">
          <div>
            <dt>Computer</dt>
            <dd>{me.computer || "Recast"}</dd>
          </div>
          {me.device && (
            <div>
              <dt>This phone</dt>
              <dd>{me.device.name}</dd>
            </div>
          )}
          <div>
            <dt>Engine</dt>
            <dd>
              {engine.state === "ready" ? "Ready" : engine.state === "starting" ? "Starting…" : engine.message || "Error"}
              {engine.provider ? ` · ${engine.provider}` : ""}
            </dd>
          </div>
          {gpu && (
            <div>
              <dt>Graphics card</dt>
              <dd>{gpu.name} ({formatBytes(gpu.memory_used)} / {formatBytes(gpu.memory_total)} in use across the system)</dd>
            </div>
          )}
        </dl>
        <p className="ph-muted ph-small-note">The engine, models, and shared folders are on this computer. This phone sends controls to its Recast session.</p>
      </section>

      {me.local && (
        <section className="ph-card ph-settings-stack">
          <header className="ph-card-head">
            <h2><span aria-hidden>🗜️</span> Default video converter</h2>
          </header>
          <div className="ph-converter-options" role="radiogroup" aria-label="Default video converter">
            {CONVERT_PROFILES.map((profile) => {
              const selected = defaultConverter === profile.id;
              const open = openConverterInfo === profile.id;
              return (
                <article className={`ph-converter-card${selected ? " is-selected" : ""}`} key={profile.id}>
                  <input className="ph-converter-radio" type="radio" name="recast-default-converter-phone"
                    id={`ph-converter-${profile.id}`} value={profile.id} checked={selected}
                    onChange={() => void changeSettings({ converter_profile: profile.id })} />
                  <label htmlFor={`ph-converter-${profile.id}`} className="ph-converter-choice">
                    <span className="cvt-radio-dot" aria-hidden />
                    <span className="ph-converter-copy">
                      <strong>{profile.shortTitle}{selected && <span className="ph-converter-default" aria-hidden="true">Default</span>}</strong>
                      <small>{profile.sizeCut.split(" (")[0]} · {profile.sizeCut.match(/\((.*)\)/)?.[1]}</small>
                      <small>{profile.lengthGuide.split(" (")[0]}</small>
                    </span>
                  </label>
                  <button type="button" className="ph-converter-info" aria-label={`Details about Converter ${profile.id.toUpperCase()}`}
                    aria-expanded={open} aria-controls={`ph-settings-converter-info-${profile.id}`}
                    title="Show what this converter achieves and its tradeoffs"
                    onClick={(event) => { event.stopPropagation(); setOpenConverterInfo(open ? null : profile.id); }}>i</button>
                  <ConverterProfileDetails profile={profile} id={`ph-settings-converter-info-${profile.id}`} hidden={!open} />
                </article>
              );
            })}
          </div>
        </section>
      )}

      {/* Theme */}
      <section className="ph-card">
        <header className="ph-card-head">
          <h2><span aria-hidden>🎨</span> Theme</h2>
        </header>
        <div className="ph-theme-grid" role="radiogroup" aria-label="Theme">
          {themes.map((theme) => (
            <button
              key={theme.id}
              type="button"
              role="radio"
              aria-checked={theme.id === themeId}
              className="ph-theme-card"
              data-theme={theme.id}
              onClick={(event) => pickTheme(theme.id, event.currentTarget)}
            >
              <span aria-hidden>{theme.emoji}</span>
              <strong>{theme.name}</strong>
            </button>
          ))}
        </div>
      </section>

      {/* Reading & Motion */}
      <section className="ph-card ph-settings-stack">
        <header className="ph-card-head">
          <h2><span aria-hidden>✨</span> Look & feel</h2>
        </header>

        <div className="field">
          <label htmlFor="ph-text-size"><span aria-hidden>🔠 </span>Text size</label>
          <output htmlFor="ph-text-size">{Math.round(sizeDraft * 100)}%</output>
          <input
            id="ph-text-size"
            type="range"
            min={0.85}
            max={1.3}
            step={0.05}
            value={sizeDraft}
            aria-valuetext={`${Math.round(sizeDraft * 100)}%`}
            style={{ "--fill": `${((sizeDraft - 0.85) / (1.3 - 0.85)) * 100}%` } as CSSProperties}
            onChange={(e) => setSizeDraft(Number(e.target.value))}
            onPointerUp={(e) => applySize(Number(e.currentTarget.value))}
            onPointerCancel={(e) => applySize(Number(e.currentTarget.value))}
            onKeyUp={(e) => applySize(Number(e.currentTarget.value))}
            onBlur={(e) => applySize(Number(e.currentTarget.value))}
          />
        </div>
        {sizeDraft !== 1 && (
          <Button look="ghost" emoji="↩️" onClick={() => applySize(1)}>Back to 100%</Button>
        )}

        <Toggle
          label="Lite mode"
          emoji="🧘"
          checked={calm}
          onChange={setCalm}
        />
        <p className="ph-muted ph-small-note">Turns off the animated 3D backdrop and blur effects. It does not change swap quality or processing.</p>

        <Toggle
          label="Show tab labels"
          emoji="🏷️"
          checked={prefs.labels}
          onChange={(labels) => setPrefs({ labels })}
        />
      </section>

      {/* Notifications */}
      <section className="ph-card ph-settings-stack">
        <header className="ph-card-head">
          <h2><span aria-hidden>🔔</span> Alerts</h2>
        </header>

        <Toggle
          label="Finish chime"
          emoji="🎵"
          checked={prefs.chime}
          onChange={(chime) => setPrefs({ chime })}
        />

        <Toggle
          label="Browser notifications"
          emoji="💬"
          checked={prefs.notify && permission === "granted"}
          disabled={permission === "denied" || permission === "unsupported"}
          onChange={(on) => void toggleNotify(on)}
        />
        <p className="ph-muted ph-small-note">
          {permission === "denied"
            ? "Notifications are blocked in browser settings. Messages inside Recast still appear."
            : permission === "unsupported"
              ? "In-page messages will let you know when swaps finish."
              : "Get a heads-up when a swap finishes while the tab is in the background."}
        </p>
        <p className="ph-muted ph-small-note">System notifications can show the target file name outside Recast, depending on your browser and phone settings.</p>
      </section>

      {/* Desktop View & Disconnect */}
      <section className="ph-card ph-settings-stack">
        <Button look="soft" emoji="🖥️" className="ph-wide-btn" onClick={() => showView("desktop")}>
          Show the full desktop page
        </Button>

        {me.local && <PhoneTerminal />}

        {!me.local ? (
          <Button
            look="soft"
            emoji="🔌"
            className="ph-wide-btn ph-btn-outline-danger"
            disabled={unpairing}
            onClick={() => setUnpairOpen(true)}
          >
            {unpairing ? "Disconnecting…" : "Disconnect this phone"}
          </Button>
        ) : (
          <p className="ph-muted ph-small-note">
            You’re viewing the phone layout directly on this computer.
          </p>
        )}
      </section>

      {bridge()?.manageUpdates && (
        <section className="ph-card ph-settings-stack">
          <header className="ph-card-head">
            <h2><span aria-hidden>⬆️</span> App updates</h2>
          </header>
          <p className="ph-muted ph-small-note">
            Check private Recast GitHub releases. A read-only GitHub token is encrypted and kept on this phone.
          </p>
          <Button look="soft" emoji="🔄" className="ph-wide-btn" onClick={() => bridge()?.manageUpdates?.()}>
            Check or manage Android updates
          </Button>
        </section>
      )}

      <ConfirmSheet
        open={unpairOpen}
        title="Disconnect this phone?"
        body="You’ll need a new pairing code from your computer to reconnect."
        confirmLabel="Disconnect"
        confirmEmoji="🔌"
        danger
        onConfirm={() => void doUnpair()}
        onClose={() => setUnpairOpen(false)}
      />
    </div>
  );
}
