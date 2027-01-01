import { useEffect, useId, useRef } from "react";
import { Button } from "../ui/ui";
import type { Confirm } from "./actions";

/** One question before something that cannot be taken back. Escape and a click beside it mean no. */
export function ConfirmDialog({ ask, onYes, onClose }: { ask: Confirm; onYes(): void; onClose(): void }) {
  const dialog = useRef<HTMLDialogElement>(null), title = useId(), body = useId();
  useEffect(() => { if (!dialog.current?.open) dialog.current?.showModal(); }, []);
  return (
    <dialog ref={dialog} className="term-ask" aria-labelledby={title} aria-describedby={body} onClose={onClose}
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <div className="term-ask-box">
        <h2 id={title}>{ask.title}</h2>
        <p id={body}>{ask.body}</p>
        <div className="term-ask-buttons">
          <Button look="ghost" autoFocus onClick={() => dialog.current?.close()}>Cancel</Button>
          <Button look="solid" onClick={() => { onYes(); dialog.current?.close(); }}>{ask.yes}</Button>
        </div>
      </div>
    </dialog>
  );
}
