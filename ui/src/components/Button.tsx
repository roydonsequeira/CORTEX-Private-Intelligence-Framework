import type { ComponentProps } from "react";

import { cx } from "@/lib/cx";

import type { IconComponent } from "./icons";

export type ButtonVariant = "primary" | "secondary" | "text" | "destructive" | "quiet";

const VARIANT_CLASS: Record<ButtonVariant, string | undefined> = {
  primary: "btn-primary",
  secondary: undefined,
  text: "btn-text",
  destructive: "btn-destructive",
  quiet: "btn-quiet"
};

/** The class names of a button, also for a link that looks like one. */
export function buttonClass(variant: ButtonVariant = "secondary", className?: string): string {
  return cx("btn", VARIANT_CLASS[variant], className);
}

type ButtonProps = ComponentProps<"button"> & {
  /** primary: one per view at most. destructive: only behind a confirmation. */
  variant?: ButtonVariant;
  icon?: IconComponent;
};

export function Button({
  variant = "secondary",
  icon: Icon,
  type = "button",
  className,
  children,
  ...rest
}: ButtonProps) {
  return (
    <button type={type} className={buttonClass(variant, className)} {...rest}>
      {Icon ? <Icon /> : null}
      {children}
    </button>
  );
}

type IconButtonProps = Omit<ComponentProps<"button">, "children"> & {
  icon: IconComponent;
  /** The button's name for screen readers, and its tooltip. */
  label: string;
};

/** A button that shows only an icon. */
export function IconButton({ icon: Icon, label, type = "button", className, ...rest }: IconButtonProps) {
  return (
    <button type={type} aria-label={label} title={label} className={cx("btn btn-icon", className)} {...rest}>
      <Icon />
    </button>
  );
}
