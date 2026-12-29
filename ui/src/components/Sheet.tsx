"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";

import { Button } from "./Button";
import { CheckIcon, CloseIcon, HiddenIcon, WarningIcon } from "./icons";

type SheetProps = {
  open: boolean;
  /** The heading; focus moves to it when the sheet opens. */
  title: ReactNode;
  /** What the sheet holds, shown in its top bar. */
  label?: string;
  /** Opened from a keyboard shortcut: appear without sliding. */
  instant?: boolean;
  /** Changes when the sheet shows something else while it stays open. */
  contentKey?: string | null;
  /** Escape or the Close button closed it; the parent sets open to false. */
  onClose: () => void;
  children: ReactNode;
};

/**
 * A source over the current page: a modal <dialog> that comes in from the
 * right, and fills the screen below 768 px. Focus moves to its title when it
 * opens and back to whatever opened it when it closes.
 */
export function Sheet({
  open,
  title,
  label = "Source email",
  instant = false,
  contentKey,
  onClose,
  children
}: SheetProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const openerRef = useRef<Element | null>(null);
  const openRef = useRef(open);
  const onCloseRef = useRef(onClose);
  const titleId = useId();

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    openRef.current = open;
    const dialog = dialogRef.current;
    if (!dialog) {
      return;
    }
    if (open && !dialog.open) {
      openerRef.current = document.activeElement;
      dialog.showModal();
      titleRef.current?.focus();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  // Something else shown in the open sheet starts at its top, with focus on its title.
  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog?.open) {
      dialog.scrollTop = 0;
      titleRef.current?.focus();
    }
  }, [contentKey]);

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
      // Escape or the Close button closed it; the parent still has it open.
      if (openRef.current) {
        onCloseRef.current();
      }
    }
    dialog.addEventListener("close", handleClose);
    return () => dialog.removeEventListener("close", handleClose);
  }, []);

  return (
    <dialog ref={dialogRef} className="sheet" aria-labelledby={titleId} data-instant={instant || undefined}>
      <div className="sheet-head on-post">
        <span className="sheet-label">{label}</span>
        {/* Closes at once, as Escape does; the close event then tells the parent. */}
        <Button variant="quiet" icon={CloseIcon} onClick={() => dialogRef.current?.close()}>
          Close
        </Button>
      </div>
      <div className="sheet-flap" aria-hidden="true" />
      <div className="sheet-body">
        <h2 id={titleId} ref={titleRef} tabIndex={-1} className="sheet-title">
          {title}
        </h2>
        {children}
      </div>
    </dialog>
  );
}

/** What Quietpost checked, at the top of a source. */
export function Findings({ children }: { children: ReactNode }) {
  return <ul className="findings">{children}</ul>;
}

/** One check: a warning, or (ok) something Quietpost confirmed. */
export function Finding({ ok = false, title, children }: { ok?: boolean; title: string; children: ReactNode }) {
  const Icon = ok ? CheckIcon : WarningIcon;
  return (
    <li className="finding" data-ok={ok || undefined}>
      <Icon />
      <p>
        <strong>{title}</strong> {children}
      </p>
    </li>
  );
}

/** The line above every envelope that says nothing in it loads. `children` adds to it. */
export function ShownAsText({ children }: { children?: ReactNode }) {
  return (
    <p className="quiet-note">
      <HiddenIcon />
      <span>Shown as text. Quietpost never loads the images or links in an email.{children}</span>
    </p>
  );
}
