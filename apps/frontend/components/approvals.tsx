"use client";
import { Check, ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Json } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, post, type Approval } from "@/lib/api";
import { timeAgo } from "@/lib/utils";

export function usePendingApprovals() {
  return useResource(() => get<Approval[]>("/api/approvals?status=pending"), [], ["approval.", "task."]);
}

export function ApprovalCard({ a, onDone, compact }: { a: Approval; onDone?: () => void; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const decide = async (approve: boolean) => {
    setBusy(true);
    try {
      await post(`/api/approvals/${a.id}/decide`, { approve });
      onDone?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="rounded-lg border border-warn/30 bg-warn/5 p-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <ShieldAlert className="size-4 shrink-0 text-warn" />
          <span className="truncate font-mono text-sm">{a.tool_name}</span>
          <Badge tone={a.risk_level === "high" ? "bad" : a.risk_level === "medium" ? "warn" : "ok"}>{a.risk_level} risk</Badge>
        </div>
        <span className="shrink-0 text-[11px] text-faint">{timeAgo(a.created_at)}</span>
      </div>
      <p className="mt-1.5 text-xs text-muted">
        {a.task_id && <Link href={`/tasks?id=${a.task_id}`} className="text-accent hover:underline">Task #{a.task_id}</Link>}
        {a.task_id && " · "}{a.reason}
      </p>
      <Json value={a.args} className={compact ? "mt-2 max-h-28" : "mt-2 max-h-48"} />
      {err && <p className="mt-2 text-xs text-bad">{err}</p>}
      <div className="mt-2.5 flex gap-2">
        <Button size="sm" variant="success" disabled={busy} onClick={() => decide(true)}><Check />Approve</Button>
        <Button size="sm" variant="danger" disabled={busy} onClick={() => decide(false)}><X />Reject</Button>
      </div>
    </div>
  );
}

/** Floating dock so approvals are never missed, whatever page is open. */
export function ApprovalsDock() {
  const { data, reload } = usePendingApprovals();
  const [hidden, setHidden] = useState(false);
  const path = usePathname();
  // The Tasks page shows approvals inline, so the dock would only duplicate them there.
  if (!data?.length || hidden || path.startsWith("/tasks")) return null;
  return (
    <div className="fixed right-4 bottom-4 z-40 w-[380px] max-w-[calc(100vw-2rem)] rounded-xl border border-warn/30 bg-panel shadow-2xl">
      <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
        <span className="text-sm font-semibold text-warn">{data.length} approval{data.length > 1 ? "s" : ""} waiting</span>
        <button className="cursor-pointer text-faint hover:text-fg" onClick={() => setHidden(true)} aria-label="Hide"><X className="size-4" /></button>
      </div>
      <div className="max-h-[60vh] space-y-2 overflow-y-auto p-3">
        {data.slice(0, 5).map((a) => <ApprovalCard key={a.id} a={a} onDone={reload} compact />)}
      </div>
    </div>
  );
}
