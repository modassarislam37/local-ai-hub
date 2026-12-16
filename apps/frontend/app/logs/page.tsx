"use client";
import { Activity } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/form";
import { Empty, ErrorNote, Json, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, qs, type LogEntry } from "@/lib/api";
import { formatTime } from "@/lib/utils";

const CATEGORIES = ["agent", "tool", "model", "approval", "task", "provider", "memory", "security", "system"];

function LogsInner() {
  const params = useSearchParams();
  const [category, setCategory] = useState("");
  const [level, setLevel] = useState("");
  const [q, setQ] = useState("");
  const [taskId, setTaskId] = useState(params.get("task_id") ?? "");
  const [open, setOpen] = useState<number | null>(null);
  const [older, setOlder] = useState<LogEntry[]>([]);
  const filters = { category, level, q, task_id: taskId };
  const logs = useResource(() => get<LogEntry[]>(`/api/logs${qs({ ...filters, limit: 100 })}`),
    [category, level, q, taskId], ["log."]);
  useEffect(() => {
    setOlder([]);
  }, [category, level, q, taskId]);
  const all = [...(logs.data ?? []), ...older];
  const loadMore = async () => {
    const last = all[all.length - 1];
    if (last) setOlder([...older, ...(await get<LogEntry[]>(`/api/logs${qs({ ...filters, before_id: last.id, limit: 100 })}`))]);
  };

  return (
    <>
      <PageHeader title="Activity Logs" description="Append-only audit trail: agent actions, tool calls, model requests, approvals, security events." />
      <div className="mb-4 flex flex-wrap gap-2">
        <Select className="w-40" value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="">All categories</option>{CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
        </Select>
        <Select className="w-36" value={level} onChange={(e) => setLevel(e.target.value)}>
          <option value="">All levels</option><option value="info">info</option><option value="warning">warning</option><option value="error">error</option>
        </Select>
        <Input className="w-32" placeholder="Task ID" value={taskId} onChange={(e) => setTaskId(e.target.value.replace(/\D/g, ""))} />
        <Input className="flex-1" placeholder="Search messages…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <ErrorNote className="mb-4">{logs.error}</ErrorNote>
      <Card>
        {!all.length ? <Empty icon={<Activity />} title="No log entries match" /> : (
          <ul className="divide-y divide-line font-mono text-xs">
            {all.map((l) => (
              <li key={l.id}>
                <button className="flex w-full cursor-pointer items-center gap-3 px-4 py-2 text-left hover:bg-panel-2/50" onClick={() => setOpen(open === l.id ? null : l.id)}>
                  <span className="w-40 shrink-0 text-faint">{formatTime(l.ts)}</span>
                  <Badge tone={l.level === "error" ? "bad" : l.level === "warning" ? "warn" : "neutral"} className="w-16 justify-center">{l.level}</Badge>
                  <span className="w-44 shrink-0 truncate text-muted">{l.category}.{l.action}</span>
                  <span className="flex-1 truncate font-sans text-[13px]">{l.message}</span>
                  {l.task_id && <Link onClick={(e) => e.stopPropagation()} href={`/tasks?id=${l.task_id}`} className="shrink-0 text-accent hover:underline">task #{l.task_id}</Link>}
                </button>
                {open === l.id && <div className="px-4 pb-3"><Json value={{ actor: l.actor, agent_id: l.agent_id, task_id: l.task_id, ...l.details }} /></div>}
              </li>
            ))}
          </ul>
        )}
      </Card>
      {all.length >= 100 && <div className="mt-4 flex justify-center"><Button variant="secondary" onClick={loadMore}>Load older</Button></div>}
    </>
  );
}

export default function LogsPage() {
  return <Suspense><LogsInner /></Suspense>;
}
