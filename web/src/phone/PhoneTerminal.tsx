import { lazy, Suspense, useState } from "react";
import { useTerminalUpkeep } from "../terminal/useStatusLine";
import { Button } from "../ui/ui";
import { Sheet } from "./Sheet";

const TerminalPage = lazy(() => import("../terminal/TerminalPage").then((module) => ({ default: module.TerminalPage })));

/** The terminal in the phone layout. The server only shows it to the computer itself, so a paired phone has no button for it. */
export function PhoneTerminal() {
  const [open, setOpen] = useState(false);
  useTerminalUpkeep();
  return (
    <>
      <Button look="soft" emoji="⌨️" className="ph-wide-btn" onClick={() => setOpen(true)}>Open the terminal</Button>
      <Sheet open={open} onClose={() => setOpen(false)} title="Terminal" full>
        <Suspense fallback={<p className="ph-muted">Opening the terminal…</p>}><TerminalPage updates={false} /></Suspense>
      </Sheet>
    </>
  );
}
