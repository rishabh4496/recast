import { useStore } from "./store";
import { Button } from "./ui/ui";
import { canInstallInApp, firstNoteLine, formatUpdateSummary, shouldShowUpdateNotice } from "./updates/helpers";

export function UpdateNotice() {
  const status = useStore((s) => s.updateStatus);
  const dismissedVersion = useStore((s) => s.dismissedUpdateVersion);
  const busy = useStore((s) => s.updateBusy);
  const dismissUpdateNotice = useStore((s) => s.dismissUpdateNotice);
  const openSettings = useStore((s) => s.openSettings);
  const startUpdateDownload = useStore((s) => s.startUpdateDownload);

  if (!shouldShowUpdateNotice(status, dismissedVersion) || !status?.update) return null;

  const update = status.update;
  const inApp = canInstallInApp(status);
  const summary = formatUpdateSummary(update);
  const noteLine = firstNoteLine(update.notes);

  const onUpdateNow = () => {
    dismissUpdateNotice(update.version);
    if (inApp && status.download.state !== "ready") {
      void startUpdateDownload();
      openSettings("about");
      return;
    }
    openSettings("about");
  };

  return (
    <div className="update-notice" role="region" aria-label="Update available">
      <div className="update-notice-body">
        <span className="update-notice-icon" aria-hidden>🔄</span>
        <div className="update-notice-copy">
          <strong className="update-notice-title">Recast {update.version} is available</strong>
          <span className="update-notice-meta">
            <span>{summary}</span>
            {noteLine && <span className="update-notice-note" title={noteLine}>{noteLine}</span>}
          </span>
        </div>
      </div>
      <div className="update-notice-actions">
        <Button look="solid" disabled={busy} onClick={onUpdateNow}>Update now</Button>
        <Button look="ghost" disabled={busy} onClick={() => dismissUpdateNotice(update.version)}>Later</Button>
      </div>
    </div>
  );
}
