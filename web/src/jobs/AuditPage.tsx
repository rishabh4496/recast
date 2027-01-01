import { AuditHistory } from "./AuditHistory";
import { Panel } from "../ui/ui";

/** Full-page view of the local swap audit records. */
export function AuditPage() {
  return (
    <Panel className="audit-page">
      <div className="audit-page-content">
        <AuditHistory limit={500} />
      </div>
    </Panel>
  );
}
