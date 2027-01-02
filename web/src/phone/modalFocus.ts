import { useEffect, type RefObject } from "react";

const FOCUSABLE = 'a[href], button, input, select, textarea, audio[controls], video[controls], [tabindex]';

function isFocusableItem(item: HTMLElement): boolean {
  if (item.tabIndex < 0 || item.hasAttribute("disabled") || item.hasAttribute("hidden")) return false;
  if (item.getAttribute("aria-hidden") === "true") return false;
  if (typeof item.closest === "function" && item.closest('[hidden], [aria-hidden="true"], fieldset[disabled]')) return false;
  const view = item.ownerDocument?.defaultView;
  if (view && typeof view.getComputedStyle === "function") {
    const style = view.getComputedStyle(item);
    if (style.display === "none" || style.visibility === "hidden") return false;
  }
  return true;
}

/** Keep Tab inside the open dialog, including when it has no controls. */
export function trapTabWithin(event: Pick<KeyboardEvent, "key" | "shiftKey" | "preventDefault">, dialog: HTMLElement) {
  if (event.key !== "Tab") return;
  const items = [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(isFocusableItem);
  if (!items.length) {
    event.preventDefault();
    dialog.focus();
    return;
  }
  const first = items[0], last = items[items.length - 1], active = dialog.ownerDocument.activeElement;
  if (event.shiftKey && (active === first || active === dialog || !dialog.contains(active))) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && (active === last || active === dialog || !dialog.contains(active))) {
    event.preventDefault();
    first.focus();
  }
}

/** Close only the topmost dialog and keep its Escape event from reaching parents. */
export function handleModalKeyDown(
  event: Pick<KeyboardEvent, "key" | "shiftKey" | "preventDefault" | "stopPropagation">,
  dialog: HTMLElement,
  onClose: () => void,
) {
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    onClose();
    return;
  }
  trapTabWithin(event, dialog);
}

/** Focus a dialog when it opens and return focus to its opener when it closes. */
export function useModalFocus<T extends HTMLElement>(dialogRef: RefObject<T | null>, open = true) {
  useEffect(() => {
    const dialog = open ? dialogRef.current : null;
    if (!dialog) return;
    const previous = dialog.ownerDocument.activeElement as HTMLElement | null;
    dialog.focus();
    return () => {
      if (previous?.isConnected) previous.focus();
    };
  }, [dialogRef, open]);
}
