import { Button } from "../ui/ui";
import { Sheet } from "./Sheet";

type ConfirmProps = {
  open: boolean;
  title: string;
  body: string;
  confirmLabel: string;
  confirmEmoji?: string;
  cancelLabel?: string;
  danger?: boolean;
  onConfirm: () => void;
  onClose: () => void;
};

export function ConfirmSheet({
  open,
  title,
  body,
  confirmLabel,
  confirmEmoji,
  cancelLabel = "Keep it",
  danger = false,
  onConfirm,
  onClose,
}: ConfirmProps) {
  return (
    <Sheet open={open} onClose={onClose} title={title} emoji={danger ? "⚠️" : "❓"}>
      <p className="ph-confirm-body">{body}</p>
      <div className="ph-confirm-actions">
        <Button look="soft" onClick={onClose}>{cancelLabel}</Button>
        <Button
          look="solid"
          emoji={confirmEmoji}
          className={danger ? "ph-btn-danger" : undefined}
          onClick={() => { onConfirm(); onClose(); }}
        >
          {confirmLabel}
        </Button>
      </div>
    </Sheet>
  );
}
