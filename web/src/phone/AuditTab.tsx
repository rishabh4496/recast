import { AuditHistory } from "../jobs/AuditHistory";

export function AuditTab() {
  return (
    <div className="ph-audit-page">
      <AuditHistory limit={500} />
    </div>
  );
}
