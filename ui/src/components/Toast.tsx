"use client";

import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";

import { Button, IconButton } from "./Button";
import { CloseIcon } from "./icons";

type ToastAction = { label: string; onClick: () => void };
type ToastItem = { id: number; message: ReactNode; action?: ToastAction; leaving: boolean };

const SHOW_MS = 5000;
const LEAVE_MS = 150;
const NONE: ToastItem[] = [];

let items: ToastItem[] = NONE;
// The newest toast, for screen readers. Dismissing a toast doesn't change it,
// so nothing is read out twice.
let announcement: { id: number; message: ReactNode } | null = null;
let nextId = 1;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of listeners) {
    listener();
  }
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Reports a result: "Unsubscribed from deals@shopkart.example". It never asks
 * a question and never takes focus. It goes after 5 s, or stays until it is
 * dismissed when it holds an action.
 */
export function toast(message: ReactNode, options: { action?: ToastAction } = {}): number {
  const id = nextId++;
  items = [...items, { id, message, action: options.action, leaving: false }];
  announcement = { id, message };
  emit();
  return id;
}

export function dismissToast(id: number) {
  if (!items.some((item) => item.id === id && !item.leaving)) {
    return;
  }
  items = items.map((item) => (item.id === id ? { ...item, leaving: true } : item));
  emit();
  window.setTimeout(() => {
    items = items.filter((item) => item.id !== id);
    // Removing text from a polite live region isn't read out.
    if (announcement?.id === id) {
      announcement = null;
    }
    emit();
  }, LEAVE_MS);
}

function useDocumentHidden() {
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    const update = () => setHidden(document.visibilityState === "hidden");
    update();
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);
  return hidden;
}

/** Counts down only while nobody is reading or using the toasts. */
function useAutoDismiss(id: number, enabled: boolean, paused: boolean) {
  const remaining = useRef(SHOW_MS);
  useEffect(() => {
    if (!enabled || paused) {
      return;
    }
    const started = Date.now();
    const timer = window.setTimeout(() => dismissToast(id), remaining.current);
    return () => {
      window.clearTimeout(timer);
      remaining.current = Math.max(0, remaining.current - (Date.now() - started));
    };
  }, [id, enabled, paused]);
}

function ToastView({ item, paused }: { item: ToastItem; paused: boolean }) {
  const { action } = item;
  useAutoDismiss(item.id, !action && !item.leaving, paused);
  return (
    <li className="toast" data-leaving={item.leaving || undefined}>
      <p className="toast-message">{item.message}</p>
      {action ? (
        <Button
          variant="text"
          onClick={() => {
            action.onClick();
            dismissToast(item.id);
          }}
        >
          {action.label}
        </Button>
      ) : null}
      <IconButton icon={CloseIcon} label="Dismiss" onClick={() => dismissToast(item.id)} />
    </li>
  );
}

/** Where toasts appear. Render it once, near the root. */
export function Toaster() {
  const list = useSyncExternalStore(subscribe, () => items, () => NONE);
  const latest = useSyncExternalStore(subscribe, () => announcement, () => null);
  const [pointerInside, setPointerInside] = useState(false);
  const [focusInside, setFocusInside] = useState(false);
  const hidden = useDocumentHidden();
  const paused = pointerInside || focusInside || hidden;

  return (
    <>
      {/* Each new toast is read out once, politely, without its buttons. */}
      <div className="sr-only" aria-live="polite">
        {latest ? <p key={latest.id}>{latest.message}</p> : null}
      </div>
      <ol
        className="toaster"
        aria-label="Notifications"
        aria-hidden={list.length === 0 || undefined}
        onPointerEnter={() => setPointerInside(true)}
        onPointerLeave={() => setPointerInside(false)}
        onFocus={() => setFocusInside(true)}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) {
            setFocusInside(false);
          }
        }}
      >
        {list.map((item) => (
          <ToastView key={item.id} item={item} paused={paused} />
        ))}
      </ol>
    </>
  );
}
