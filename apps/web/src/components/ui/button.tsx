"use client";

import Link from "next/link";
import { forwardRef, useState, type ButtonHTMLAttributes, type ComponentProps, type ReactNode } from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const button = cva(
  "inline-flex items-center justify-center gap-2 rounded-md border font-semibold whitespace-nowrap select-none " +
    "transition-colors disabled:cursor-not-allowed disabled:opacity-55 aria-busy:cursor-progress",
  {
    variants: {
      variant: {
        primary: "border-airway bg-airway text-airway-ink hover:brightness-110",
        secondary: "border-rule bg-surface text-ink hover:border-ink-2",
        ghost: "border-transparent bg-transparent text-airway hover:bg-sunken",
        danger: "border-alert bg-surface text-alert hover:bg-alert hover:text-surface",
        stop: "border-alert bg-alert text-surface hover:brightness-110",
        clearance: "border-clearance bg-clearance text-surface hover:brightness-110",
      },
      size: {
        sm: "h-8 px-2.5 text-sm",
        md: "h-10 px-4 text-sm",
        lg: "h-12 px-5 text-base",
        icon: "h-9 w-9",
      },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof button> & { busy?: boolean };

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { className, variant, size, busy, disabled, children, type, ...rest },
  ref,
) {
  return (
    <button ref={ref} type={type ?? "button"} className={cn(button({ variant, size }), className)} disabled={disabled || busy} aria-busy={busy || undefined} {...rest}>
      {busy ? <span aria-hidden className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-r-transparent" /> : null}
      {children}
    </button>
  );
});

export function LinkButton({ className, variant, size, ...rest }: ComponentProps<typeof Link> & VariantProps<typeof button>) {
  return <Link className={cn(button({ variant, size }), "no-underline hover:no-underline", className)} {...rest} />;
}

/**
 * A button for actions that cannot be taken back. The first press shows what will happen; the second,
 * separate press does it.
 */
export function ConfirmButton({
  label,
  confirmLabel,
  explain,
  onConfirm,
  busy,
  variant = "danger",
  size = "sm",
  disabled,
  testId,
}: {
  label: ReactNode;
  confirmLabel: string;
  explain: string;
  onConfirm: () => void;
  busy?: boolean;
  variant?: VariantProps<typeof button>["variant"];
  size?: VariantProps<typeof button>["size"];
  disabled?: boolean;
  testId?: string;
}) {
  const [armed, setArmed] = useState(false);
  if (!armed) {
    return (
      <Button variant={variant === "stop" ? "danger" : variant} size={size} onClick={() => setArmed(true)} disabled={disabled} data-testid={testId}>
        {label}
      </Button>
    );
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-2 rounded-md border border-alert bg-surface px-2 py-1.5" role="group" aria-label={explain}>
      <span className="max-w-64 text-sm text-ink">{explain}</span>
      <Button
        variant={variant}
        size="sm"
        busy={busy}
        data-testid={testId ? `${testId}-confirm` : undefined}
        onClick={() => {
          onConfirm();
          setArmed(false);
        }}
      >
        {confirmLabel}
      </Button>
      <Button variant="ghost" size="sm" onClick={() => setArmed(false)}>
        Keep as is
      </Button>
    </span>
  );
}
