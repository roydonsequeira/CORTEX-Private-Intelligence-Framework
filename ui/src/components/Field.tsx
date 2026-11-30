import { useId, type ComponentProps, type ReactNode } from "react";

import { cx } from "@/lib/cx";

import { ErrorIcon } from "./icons";

type FieldText = {
  /** Always visible; a placeholder is never the label. */
  label: ReactNode;
  hint?: ReactNode;
  /** Shown next to the field, with how to fix it. */
  error?: ReactNode;
};

function useFieldIds(id: string | undefined, hint: ReactNode, error: ReactNode) {
  const generated = useId();
  const field = id ?? generated;
  const describedBy = cx(hint ? `${field}-hint` : undefined, error ? `${field}-error` : undefined);
  return { field, hint: `${field}-hint`, error: `${field}-error`, describedBy: describedBy || undefined };
}

function FieldFrame({
  ids,
  label,
  hint,
  error,
  className,
  children
}: FieldText & { ids: ReturnType<typeof useFieldIds>; className?: string; children: ReactNode }) {
  return (
    <div className={cx("field", className)}>
      <label className="field-label" htmlFor={ids.field}>
        {label}
      </label>
      {hint ? (
        <p id={ids.hint} className="field-hint">
          {hint}
        </p>
      ) : null}
      {children}
      {error ? (
        <p id={ids.error} className="field-error">
          <ErrorIcon />
          <span>{error}</span>
        </p>
      ) : null}
    </div>
  );
}

export function TextField({
  label,
  hint,
  error,
  id,
  className,
  type = "text",
  ...input
}: FieldText & ComponentProps<"input">) {
  const ids = useFieldIds(id, hint, error);
  return (
    <FieldFrame ids={ids} label={label} hint={hint} error={error} className={className}>
      <input
        id={ids.field}
        type={type}
        className="input"
        aria-invalid={error ? true : undefined}
        aria-describedby={ids.describedBy}
        {...input}
      />
    </FieldFrame>
  );
}

export function TextArea({ label, hint, error, id, className, ...textarea }: FieldText & ComponentProps<"textarea">) {
  const ids = useFieldIds(id, hint, error);
  return (
    <FieldFrame ids={ids} label={label} hint={hint} error={error} className={className}>
      <textarea
        id={ids.field}
        className="input"
        aria-invalid={error ? true : undefined}
        aria-describedby={ids.describedBy}
        {...textarea}
      />
    </FieldFrame>
  );
}
