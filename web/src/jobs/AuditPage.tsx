import { AuditHistory } from "./AuditHistory";
import { AuditLive } from "./AuditLive";
import { Panel } from "../ui/ui";

/** Full-page view of the local swap audit records. */
export function AuditPage() {
  return (
    <Panel className="audit-page">
      <div className="audit-page-content">
        <AuditLive />
        <AuditHistory limit={500} />
      </div>
    </Panel>
  );
}
