"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";

import { Button } from "./Button";

type ConfirmDialogProps = {
  open: boolean;
  title: ReactNode;
  /** Names the action by what it does, as the button that opened the dialog did. */
  confirmLabel: string;
  cancelLabel?: string;
  /** Deletes or discards something: the confirm button is red. */
  destructive?: boolean;
  onConfirm: () => void;
  /** Cancel, or Escape. */
  onCancel: () => void;
  /** Exactly what will happen, such as the request that will be sent (I8). */
  children: ReactNode;
};

/**
 * An approval or a destructive confirmation, the only uses of a dialog. Focus
 * starts on the least risky button, Cancel, and returns to the opener after.
 */
export function ConfirmDialog({
  open,
  title,
  confirmLabel,
  cancelLabel = "Cancel",
  destructive = false,
  onConfirm,
  onCancel,
  children
}: ConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const openerRef = useRef<Element | null>(null);
  const openRef = useRef(open);
  const onCancelRef = useRef(onCancel);
  const titleId = useId();
  const bodyId = useId();

  useEffect(() => {
    onCancelRef.current = onCancel;
  }, [onCancel]);

  useEffect(() => {
    openRef.current = open;
    const dialog = dialogRef.current;
    if (!dialog) {
      return;
    }
    if (open && !dialog.open) {
      openerRef.current = document.activeElement;
      dialog.showModal();
      cancelRef.current?.focus();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) {
      return;
    }
    function handleClose() {
      const opener = openerRef.current;
      openerRef.current = null;
      if (opener instanceof HTMLElement && opener.isConnected) {
        opener.focus();
      }
      if (openRef.current) {
        onCancelRef.current();
      }
    }
    dialog.addEventListener("close", handleClose);
    return () => dialog.removeEventListener("close", handleClose);
  }, []);

  return (
    // The body is the dialog's description, so a screen reader reads out what
    // will happen along with the title.
    <dialog ref={dialogRef} className="modal" aria-labelledby={titleId} aria-describedby={bodyId}>
      <div className="modal-body">
        <h2 id={titleId} className="modal-title">
          {title}
        </h2>
        <div id={bodyId} className="modal-text">
          {children}
        </div>
      </div>
      <div className="modal-actions">
        <Button ref={cancelRef} onClick={onCancel}>
          {cancelLabel}
        </Button>
        <Button variant={destructive ? "destructive" : "primary"} onClick={onConfirm}>
          {confirmLabel}
        </Button>
      </div>
    </dialog>
  );
}

/** The request an approval will send, word for word, in a band: it came from the email's headers. */
export function ApprovalRequest({ children }: { children: string }) {
  return <p className="request">{children}</p>;
}
