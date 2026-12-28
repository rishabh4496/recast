import { useEffect, useState } from "react";
import { useStore } from "../store";
import { Toggle } from "../ui/ui";

type Permission = NotificationPermission | "unsupported";
const readPermission = (): Permission => ("Notification" in window ? Notification.permission : "unsupported");

export function NotifySection() {
  const prefs = useStore((s) => s.prefs), setPrefs = useStore((s) => s.setPrefs), toast = useStore((s) => s.toast);
  const [permission, setPermission] = useState<Permission>(readPermission);
  const [asking, setAsking] = useState(false);

  // The browser may change its mind while the page is open, for example after a visit to its site settings.
  useEffect(() => {
    const refresh = () => setPermission(readPermission());
    addEventListener("focus", refresh);
    return () => removeEventListener("focus", refresh);
  }, []);

  const changeNotify = async (on: boolean) => {
    if (!on) { setPrefs({ notify: false }); return; }
    if (permission === "unsupported") { toast("This browser cannot show desktop messages"); return; }
    if (permission === "denied") { toast("Your browser has blocked desktop messages for this page"); return; }
    if (permission === "granted") { setPrefs({ notify: true }); return; }
    setAsking(true);
    try {
      const answer = await Notification.requestPermission();
      setPermission(answer);
      if (answer === "granted") { setPrefs({ notify: true }); toast("Desktop messages are on", "success"); }
      else setPrefs({ notify: false });
    } catch {
      setPermission(readPermission());
    } finally {
      setAsking(false);
    }
  };

  const blocked = permission === "denied";
  const unsupported = permission === "unsupported";
  return (
    <section className="set-section" aria-labelledby="set-h-notify">
      <header className="set-section-head">
        <h2 id="set-h-notify"><span aria-hidden>🔔</span> When a swap is done</h2>
        <p>How Recast tells you that the last swap in the queue has finished.</p>
      </header>
      <div className="set-card set-toggles">
        <Toggle emoji="🔔" label="Chime" checked={prefs.chime} onChange={(chime) => setPrefs({ chime })}
          hint="Plays a short three-note sound when the last swap in the queue finishes." />
        <Toggle emoji="💬" label="Desktop message" checked={prefs.notify && permission === "granted"} disabled={blocked || unsupported || asking}
          onChange={(on) => void changeNotify(on)}
          hint="Shows a message from Recast when the last swap finishes while this tab is in the background." />
        <Toggle emoji="🖼️" label="Open the result" checked={prefs.showResults} onChange={(showResults) => setPrefs({ showResults })}
          hint="Shows the finished swap on the stage when you are on the studio page and nothing else is waiting." />
      </div>
      {asking && <p className="set-note" role="status"><span aria-hidden>⏳</span> Waiting for your answer in the browser's prompt…</p>}
      {blocked && (
        <p className="set-warn" role="status">
          <span aria-hidden>🚫</span> <span>Your browser has blocked desktop messages for this page. To turn them on, allow notifications for this site in the browser's site settings, then come back here.</span>
        </p>
      )}
      {unsupported && (
        <p className="set-warn" role="status">
          <span aria-hidden>🚫</span> <span>This browser does not offer desktop messages. The chime and the toast in Recast will still tell you when a swap is done.</span>
        </p>
      )}
    </section>
  );
}
