import { AuditHistory } from "../jobs/AuditHistory";
import { AuditLive } from "../jobs/AuditLive";

export function AuditTab() {
  return (
    <div className="ph-audit-page">
      <AuditLive />
      <AuditHistory limit={500} />
    </div>
  );
}
