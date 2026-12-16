import { cva, type VariantProps } from "class-variance-authority";
import type { HTMLAttributes } from "react";
import { cn } from "@/lib/utils";

const badge = cva("inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px] font-medium leading-none", {
  variants: {
    tone: {
      neutral: "border-line bg-panel-2 text-muted",
      ok: "border-ok/30 bg-ok/10 text-ok",
      warn: "border-warn/30 bg-warn/10 text-warn",
      bad: "border-bad/30 bg-bad/10 text-bad",
      info: "border-info/30 bg-info/10 text-info",
      accent: "border-accent/30 bg-accent/10 text-accent",
    },
  },
  defaultVariants: { tone: "neutral" },
});

export type Tone = NonNullable<VariantProps<typeof badge>["tone"]>;

export function Badge({ className, tone, ...p }: HTMLAttributes<HTMLSpanElement> & VariantProps<typeof badge>) {
  return <span className={cn(badge({ tone }), className)} {...p} />;
}

const STATUS_TONE: Record<string, Tone> = {
  online: "ok", ready: "ok", completed: "ok", succeeded: "ok", approved: "ok", info: "neutral",
  offline: "bad", error: "bad", failed: "bad", denied: "bad", rejected: "bad", timeout: "bad",
  awaiting_approval: "warn", pending: "warn", interrupted: "warn", warning: "warn", configured: "warn",
  running: "info", planning: "info", verifying: "info",
  cancelled: "neutral", stopped: "neutral", unknown: "neutral", created: "neutral", expired: "neutral",
  low: "ok", medium: "warn", high: "bad",
  supervised: "ok", controlled: "warn", restricted: "info",
};

export function toneFor(status: string): Tone {
  return STATUS_TONE[status] ?? "neutral";
}

export function StatusBadge({ status, className }: { status: string; className?: string }) {
  const tone = toneFor(status);
  const live = ["running", "planning", "verifying"].includes(status);
  return (
    <Badge tone={tone} className={className}>
      <span className={cn("size-1.5 rounded-full bg-current", live && "animate-pulse")} />
      {status.replaceAll("_", " ")}
    </Badge>
  );
}
