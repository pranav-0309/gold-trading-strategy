import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold uppercase tracking-wide",
  {
    variants: {
      variant: {
        default: "bg-[var(--color-bg-elevated)] text-[var(--color-text-primary)]",
        bull: "bg-[var(--color-state-bull)]/15 text-[var(--color-state-bull)] border border-[var(--color-state-bull)]/40",
        bear: "bg-[var(--color-state-bear)]/15 text-[var(--color-state-bear)] border border-[var(--color-state-bear)]/40",
        mixed: "bg-[var(--color-state-mixed)]/15 text-[var(--color-state-mixed)] border border-[var(--color-state-mixed)]/40",
        gold: "bg-[var(--color-accent-gold)]/15 text-[var(--color-accent-gold)] border border-[var(--color-accent-gold)]/40",
      },
    },
    defaultVariants: { variant: "default" },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
