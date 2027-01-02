import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api } from "../api/client";
import type { Pairing, PhoneAccess, SharedFolder } from "../api/types";
import { isStandaloneMode, runtimeCopy } from "../standalone-copy";
import { useStore } from "../store";
import { Button, Toggle } from "../ui/ui";
import { errorText } from "./format";
import "./phone.css";

type ShareIdea = { name: string; path: string };

export function PhoneSection() {
  const toast = useStore((s) => s.toast), phonesChanged = useStore((s) => s.phonesChanged);
  const copy = runtimeCopy(useStore((s) => isStandaloneMode(s.engine)));
  const pathId = useId();
  const [access, setAccess] = useState<PhoneAccess | null>(null);
  const [folders, setFolders] = useState<SharedFolder[]>([]);
  const [ideas, setIdeas] = useState<ShareIdea[]>([]);
  const [loading, setLoading] = useState(true);
  const [switching, setSwitching] = useState(false);
  const [pairingBusy, setPairingBusy] = useState(false);
  const [pairingAddress, setPairingAddress] = useState("");
  const [folderPath, setFolderPath] = useState("");
  const [sharing, setSharing] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const [showFingerprint, setShowFingerprint] = useState(false);
  const [showWifiHint, setShowWifiHint] = useState(false);
  const [wifiHintSeen, setWifiHintSeen] = useState(() => {
    try { return window.sessionStorage.getItem("recast-phone-wifi-hint") === "seen"; } catch { return false; }
  });
  const [connectedName, setConnectedName] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now() / 1000);
  const latest = useRef(0);
  const refreshTicket = useRef(0);
  const pairingStopSeq = useRef(0);
  const editingRef = useRef<string | null>(null);
  editingRef.current = editing;
  const mounted = useRef(true);
  const pairingRef = useRef<Pairing | null>(null);
  const pairingDeviceIds = useRef<Set<string> | null>(null);
  const removingNow = useRef<string | null>(null);
  const renamingNow = useRef<string | null>(null);
  const unsharingNow = useRef<string | null>(null);
  const pickerBusy = useRef(false);

  pairingRef.current = access?.pairing ?? null;

  const refresh = useCallback(async () => {
    const ticket = ++latest.current;
    const myRefresh = ++refreshTicket.current;
    setLoading(true);
    try {
      const [phoneResult, folderResult, ideaResult] = await Promise.allSettled([
        api.phones(), api.sharedFolders(), api.shareIdeas(),
      ]);
      if (ticket !== latest.current) return;
      if (phoneResult.status === "fulfilled") {
        const next = phoneResult.value;
        if (next.pairing && !pairingDeviceIds.current) pairingDeviceIds.current = new Set(next.devices.map((device) => device.id));
        const added = pairingRef.current && pairingDeviceIds.current
          ? next.devices.find((device) => !pairingDeviceIds.current?.has(device.id))
          : undefined;
        if (added) {
          pairingRef.current = null;
          pairingDeviceIds.current = null;
          setAccess({ ...next, pairing: null });
          setConnectedName(added.name);
          toast(`${added.name} is connected to Recast 🎉`, "success");
          void api.stopPairing().catch(() => {});
        } else {
          setAccess(next);
        }
      } else {
        toast(errorText(phoneResult.reason), "error");
      }
      if (folderResult.status === "fulfilled") setFolders(folderResult.value);
      else toast(errorText(folderResult.reason), "error");
      if (ideaResult.status === "fulfilled") setIdeas(ideaResult.value);
      else toast(errorText(ideaResult.reason), "error");
    } finally {
      if (mounted.current && myRefresh === refreshTicket.current) setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void refresh();
  }, [phonesChanged, refresh]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      latest.current++;
      if (pairingRef.current) void api.stopPairing().catch(() => {});
    };
  }, []);

  useEffect(() => {
    const expires = access?.pairing?.expires;
    if (!expires) return;
    if (expirySeconds(expires) <= Date.now() / 1000) return;
    const timer = window.setInterval(() => {
      const current = Date.now() / 1000;
      setNow(current);
      if (expirySeconds(expires) <= current) window.clearInterval(timer);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [access?.pairing?.code, access?.pairing?.expires]);

  useEffect(() => {
    if (!access?.on || wifiHintSeen) return;
    setWifiHintSeen(true);
    try { window.sessionStorage.setItem("recast-phone-wifi-hint", "seen"); } catch { /* browser storage may be off */ }
  }, [access?.on, wifiHintSeen]);

  const switchAccess = async (on: boolean) => {
    if (switching) return;
    const ticket = ++latest.current;
    if (!on) pairingStopSeq.current += 1;
    setSwitching(true);
    try {
      const next = await api.switchPhones(on);
      if (ticket !== latest.current) return;
      setAccess(next);
      if (!on) {
        pairingRef.current = null;
        pairingDeviceIds.current = null;
        setEditing(null);
        setEditName("");
        setRemoving(null);
        setConnectedName(null);
        setShowFingerprint(false);
      } else if (!wifiHintSeen) {
        setShowWifiHint(true);
        setWifiHintSeen(true);
        try { window.sessionStorage.setItem("recast-phone-wifi-hint", "seen"); } catch { /* browser storage may be off */ }
      }
    } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
    finally { if (mounted.current) setSwitching(false); }
  };

  const startPairing = async (address?: string) => {
    if (pairingBusy) return;
    const ticket = ++latest.current;
    const stopAtStart = pairingStopSeq.current;
    const chosenAddress = address ?? (pairingAddress || access?.addresses[0]);
    const previousIds = pairingDeviceIds.current;
    pairingDeviceIds.current = new Set((access?.devices ?? []).map((device) => device.id));
    setPairingBusy(true);
    setConnectedName(null);
    try {
      const pairing = await api.startPairing(chosenAddress);
      if (!mounted.current || stopAtStart !== pairingStopSeq.current) {
        void api.stopPairing().catch(() => {});
        return;
      }
      if (ticket !== latest.current) return;
      if (chosenAddress) setPairingAddress(chosenAddress);
      setAccess((current) => current ? { ...current, pairing } : current);
      setNow(Date.now() / 1000);
      setShowFingerprint(false);
    } catch (error) {
      pairingDeviceIds.current = previousIds;
      if (mounted.current) toast(errorText(error), "error");
    }
    finally { if (mounted.current) setPairingBusy(false); }
  };

  const stopPairing = async () => {
    latest.current++;
    pairingStopSeq.current += 1;
    pairingRef.current = null;
    pairingDeviceIds.current = null;
    setAccess((current) => current ? { ...current, pairing: null } : current);
    try { await api.stopPairing(); } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
  };

  const rename = async (event: FormEvent, id: string) => {
    event.preventDefault();
    if (renamingNow.current) return;
    const name = editName.trim();
    if (!name) { toast("Give this phone a name first", "error"); return; }
    renamingNow.current = id;
    const ticket = ++latest.current;
    try {
      const next = await api.renamePhone(id, name);
      if (ticket === latest.current) setAccess(next);
      if (mounted.current && editingRef.current === id) {
        setEditing(null);
        setEditName("");
      }
    } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
    finally { renamingNow.current = null; }
  };

  const removePhone = async (id: string) => {
    // A second click while the first request is on its way would ask again and be told "no longer paired".
    if (removingNow.current) return;
    removingNow.current = id;
    const ticket = ++latest.current;
    try {
      const next = await api.removePhone(id);
      if (ticket !== latest.current) return;
      setAccess(next);
      setRemoving(null);
      if (editing === id) setEditing(null);
    } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
    finally { removingNow.current = null; }
  };

  const addFolder = async (path: string) => {
    const clean = path.trim().replace(/^"+|"+$/g, "");
    if (!clean || sharing) return;
    const ticket = ++latest.current;
    setSharing(true);
    try {
      const next = await api.shareFolder(clean);
      if (ticket === latest.current) setFolders(next);
      if (mounted.current) setFolderPath((current) => (current === path ? "" : current));
    } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
    finally { if (mounted.current) setSharing(false); }
  };

  const chooseFolder = async () => {
    if (pickerBusy.current || sharing) return;
    pickerBusy.current = true;
    setPickerOpen(true);
    try {
      const result = await api.pickFolder();
      if (!mounted.current) return;
      if (result.path) await addFolder(result.path);
      else toast("The folder window closed without a choice");
    } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
    finally {
      pickerBusy.current = false;
      if (mounted.current) setPickerOpen(false);
    }
  };

  const unshare = async (id: string) => {
    if (unsharingNow.current) return;
    unsharingNow.current = id;
    const ticket = ++latest.current;
    try {
      const next = await api.unshareFolder(id);
      if (ticket !== latest.current) return;
      setFolders(next);
    } catch (error) { if (mounted.current) toast(errorText(error), "error"); }
    finally { unsharingNow.current = null; }
  };

  const sharedPaths = new Set(folders.map((folder) => normalPath(folder.path ?? "")));
  const availableIdeas = ideas.filter((idea) => !sharedPaths.has(normalPath(idea.path)));
  const pairing = access?.pairing ?? null;
  const secondsLeft = pairing ? Math.max(0, Math.ceil(expirySeconds(pairing.expires) - now)) : 0;
  const code = pairing?.code.replace(/[^a-z0-9]/gi, "").toUpperCase() ?? "";

  return (
    <section className="set-section phone-section" aria-labelledby="set-h-phone">
      <header className="set-section-head">
        <h2 id="set-h-phone"><span aria-hidden>📱</span> Phone</h2>
        <p>Pair a phone with this computer over a trusted private network.</p>
      </header>

      <div className="set-block">
        <h3 className="set-h3">Phone access</h3>
        <div className="set-card phone-access-card">
          <Toggle emoji="📱" label="Use Recast on my phone" checked={access?.on ?? false}
            disabled={loading || switching || access?.available === false} onChange={(on) => void switchAccess(on)} />
          <p className="set-hint">The connection is encrypted and requires pairing. Paired phones can use Recast and browse the folders you share; remove a phone here to revoke its access. Some VPNs also count as private networks.</p>
          {access?.available === false && <p className="set-warn" role="status"><span aria-hidden>⚠️</span><span>{copy.phoneAccessUnavailable}</span></p>}
          {access?.error && <p className="set-error" role="alert"><span aria-hidden>⚠️</span><span>{access.error}</span></p>}
          {showWifiHint && access?.on && <p className="set-note phone-wifi-hint" role="status"><span aria-hidden>💡</span><span>Windows may ask whether Python may use the network. Allow it for private networks.</span><Button look="ghost" onClick={() => setShowWifiHint(false)}>Got it</Button></p>}
        </div>
      </div>

      {access?.on && (
        <>
          <div className="set-block">
            <div className="set-block-head">
              <h3 className="set-h3">Connect a phone</h3>
              {!pairing && <Button look="solid" emoji="➕" disabled={pairingBusy} onClick={() => void startPairing()}>{pairingBusy ? "Making a code…" : "Connect a phone"}</Button>}
            </div>
            {connectedName && <p className="set-note phone-connected-note" role="status"><span aria-hidden>🎉</span><span>{connectedName} is connected. You can close this message and connect another phone.</span><Button look="ghost" onClick={() => setConnectedName(null)}>Close</Button></p>}
            {pairing && (
              <div className="set-card phone-pair-card">
                {secondsLeft > 0 ? (
                  <div className="phone-pair-layout">
                    <div className="phone-qr-tile"><img src={pairing.qr} alt="Pairing QR code" /></div>
                    <div className="phone-pair-details">
                      <p className="phone-pair-code-label">Code to type</p>
                      <p className="phone-pair-code" aria-label={`Pairing code ${code.slice(0, 4)} ${code.slice(4)}`}>{code.slice(0, 4)} {code.slice(4)}</p>
                      <p className="phone-countdown">Code expires in {formatCountdown(secondsLeft)}</p>
                      {access.addresses.length > 1 ? (
                        <label className="phone-address-label">Wi-Fi address
                          <select className="set-input phone-address-select" value={pairingAddress || access.addresses[0]} disabled={pairingBusy}
                            onChange={(event) => { void startPairing(event.target.value); }}>
                            {access.addresses.map((address) => <option key={address} value={address}>{address}</option>)}
                          </select>
                        </label>
                      ) : access.addresses[0] && <p className="phone-address"><span>Wi-Fi address</span><code>{access.addresses[0]}</code></p>}
                      <ol className="phone-steps">
                        <li>The first time, scan this code with the phone's camera. The browser warns once, because Recast made its own certificate: tap Advanced, then Proceed.</li>
                        <li>Tap “Get the Android app” there and install it. You can also <a href="/recast.apk" download="recast.apk">save the app here</a> and send it to your phone.</li>
                        <li>Open the app and scan the code once more. Without the app, connect in the browser.</li>
                      </ol>
                      <Button look="ghost" onClick={() => setShowFingerprint((shown) => !shown)} aria-expanded={showFingerprint} aria-controls="phone-fingerprint">
                        {showFingerprint ? "Hide the certificate" : "Show the certificate"}
                      </Button>
                      {showFingerprint && <div id="phone-fingerprint" className="phone-fingerprint" aria-label="Certificate fingerprint">
                        <span>Certificate fingerprint</span><code>{fingerprintGroups(access.fingerprint).map((group, index) => <span key={`${group}-${index}`}>{group}</span>)}</code>
                      </div>}
                    </div>
                  </div>
                ) : (
                  <div className="phone-expired" role="status">
                    <p>This code has expired. Make a fresh one to connect your phone.</p>
                    <Button look="solid" emoji="🔄" disabled={pairingBusy} onClick={() => void startPairing()}>New code</Button>
                  </div>
                )}
                <div className="phone-pair-actions">
                  {secondsLeft > 0 && <Button look="ghost" emoji="🔄" disabled={pairingBusy} onClick={() => void startPairing()}>New code</Button>}
                  <Button look="ghost" onClick={() => void stopPairing()}>Cancel</Button>
                </div>
              </div>
            )}
          </div>

          <div className="set-block">
            <h3 className="set-h3">Your phones</h3>
            {access.devices.length ? (
              <ul className="phone-device-list">
                {access.devices.map((device) => (
                  <li className="phone-device" key={device.id}>
                    {editing === device.id ? (
                      <form className="phone-rename-form" onSubmit={(event) => void rename(event, device.id)}>
                        <label className="set-sr" htmlFor={`${pathId}-rename`}>Phone name</label>
                        <input id={`${pathId}-rename`} className="set-input" value={editName} maxLength={80} autoFocus
                          onChange={(event) => setEditName(event.target.value)} onKeyDown={(event) => { if (event.key === "Escape") setEditing(null); }} />
                        <Button look="solid" type="submit">Save</Button>
                        <Button look="ghost" onClick={() => setEditing(null)}>Cancel</Button>
                      </form>
                    ) : (
                      <div className="phone-device-info">
                        <button type="button" className="phone-device-name" onClick={() => { setEditing(device.id); setEditName(device.name); setRemoving(null); }} aria-label={`Rename ${device.name}`} title="Rename this phone">{device.name}</button>
                        <span className="phone-device-seen">{device.online ? <><i className="phone-online-dot" aria-hidden />connected</> : timeAgo(device.last_seen)}</span>
                      </div>
                    )}
                    <div className="phone-device-actions">
                      {removing === device.id ? <>
                        <Button className="set-danger-btn" onClick={() => void removePhone(device.id)}>Really?</Button>
                        <Button look="ghost" onClick={() => setRemoving(null)}>Keep</Button>
                      </> : <Button look="ghost" className="phone-remove" onClick={() => { setRemoving(device.id); setEditing(null); }}>Remove</Button>}
                    </div>
                  </li>
                ))}
              </ul>
            ) : <div className="set-card set-empty" role="status"><p>No phones are connected yet.</p></div>}
            <p className="set-hint">Choose a phone name to rename it. Last seen updates when it connects to Recast.</p>
          </div>

          <div className="set-block">
            <h3 className="set-h3">Folders my phone may see</h3>
            <p className="set-hint">Paired phones can browse photos, videos, and .fsz face-set files in these folders and submit swaps. They cannot change or delete the shared files from Recast.</p>
            {folders.length ? <ul className="phone-folder-list">
              {folders.map((folder) => <li className="phone-folder" key={folder.id}>
                <div className="phone-folder-info"><code>{folder.path ?? folder.name}</code>{folder.missing && <span className="phone-missing">Missing</span>}</div>
                <Button look="ghost" className="phone-remove" aria-label={`Remove shared folder ${folder.name}`} onClick={() => void unshare(folder.id)}>Remove</Button>
              </li>)}
            </ul> : <div className="set-card set-empty" role="status"><p>No folders are shared yet.</p></div>}
            <div className="phone-folder-controls">
              <Button emoji="📂" disabled={pickerOpen || sharing} onClick={() => void chooseFolder()}>{pickerOpen ? "Waiting for the folder window…" : "Choose a folder"}</Button>
              {pickerOpen && <p className="set-hint phone-picker-hint" role="status">The folder window is open on this computer. Close it to continue.</p>}
              <form className="phone-path-form" onSubmit={(event) => { event.preventDefault(); void addFolder(folderPath); }}>
                <label className="set-sr" htmlFor={pathId}>Folder path</label>
                <input id={pathId} className="set-input" type="text" value={folderPath} spellCheck={false} autoComplete="off" placeholder="Type a folder path"
                  onChange={(event) => setFolderPath(event.target.value)} />
                <Button look="solid" type="submit" disabled={sharing || !folderPath.trim()}>{sharing ? "Adding…" : "Add folder"}</Button>
              </form>
              {!!availableIdeas.length && <div className="phone-folder-ideas" aria-label="Suggested folders">
                <span>Quick add</span>
                {availableIdeas.map((idea) => <Button key={idea.path} look="ghost" emoji="📂" title={idea.path} disabled={sharing} onClick={() => void addFolder(idea.path)}>{idea.name}</Button>)}
              </div>}
            </div>
          </div>
        </>
      )}
    </section>
  );
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
function timeAgo(timestamp: number) {
  const seconds = Math.max(0, Date.now() / 1000 - timestamp);
  if (seconds < 60) return "just now";
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]] as const) {
    if (seconds >= size) return relative.format(-Math.floor(seconds / size), unit);
  }
  return "just now";
}

function expirySeconds(timestamp: number) {
  return timestamp > 1_000_000_000_000 ? timestamp / 1000 : timestamp;
}

function formatCountdown(seconds: number) {
  const minutes = Math.floor(seconds / 60), rest = seconds % 60;
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

function fingerprintGroups(fingerprint: string) {
  const bytes = fingerprint.includes(":") || /\s/.test(fingerprint)
    ? fingerprint.split(/[:\s]+/).filter(Boolean)
    : fingerprint.match(/.{1,2}/g) ?? [];
  const groups: string[] = [];
  for (let index = 0; index < bytes.length; index += 4) groups.push(bytes.slice(index, index + 4).join(":"));
  return groups.length ? groups : [fingerprint || "Not available"];
}

function normalPath(path: string) {
  return path.replace(/[\\/]+/g, "\\").replace(/\\$/, "").toLocaleLowerCase();
}
