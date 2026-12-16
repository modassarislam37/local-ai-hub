"use client";
import { Activity, Bot, Boxes, Brain, ListChecks, RefreshCw, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { StatusBadge, Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Empty, ErrorNote, PageHeader, Stat } from "@/components/ui/misc";
import { CommandCenter } from "@/components/command-center";
import { DashboardManage } from "@/components/dashboard-manage";
import { SubscriptionsCard } from "@/components/subscriptions-card";
import { useResource } from "@/hooks/use-resource";
import { get, post, type Dashboard } from "@/lib/api";
import { timeAgo } from "@/lib/utils";

function uptime(s: number) {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m ${s % 60}s`;
}

export default function DashboardPage() {
  const { data, error, reload } = useResource(() => get<Dashboard>("/api/dashboard"), [],
    ["task.", "provider.", "log.", "approval."]);
  const [discovering, setDiscovering] = useState(false);
  const [version, setVersion] = useState(0);
  const discover = async () => {
    setDiscovering(true);
    try { await post("/api/providers/discover"); await reload(); } finally { setDiscovering(false); }
  };
  const online = data?.providers.filter((p) => p.status === "online" && p.kind !== "test") ?? [];

  return (
    <>
      <PageHeader title="Dashboard" description="Command the whole hub from here: type a command, or manage agents and APIs below."
        actions={<Button variant="secondary" onClick={discover} disabled={discovering}>
          <RefreshCw className={discovering ? "animate-spin" : ""} />Discover runtimes</Button>} />
      <ErrorNote className="mb-4">{error && `Cannot reach the backend: ${error}`}</ErrorNote>
      <CommandCenter onChanged={() => { setVersion((v) => v + 1); reload(); }} />
      <SubscriptionsCard onChanged={() => setVersion((v) => v + 1)} />
      <DashboardManage version={version} />
      {data && (
        <>
          {online.length === 0 && (
            <div className="mb-6 rounded-xl border border-warn/30 bg-warn/5 p-4 text-sm">
              <p className="font-medium text-warn">No local model runtime detected</p>
              <p className="mt-1 text-muted">
                Install <a className="text-accent hover:underline" href="https://ollama.com/download" target="_blank" rel="noreferrer">Ollama</a>,
                then run <code className="rounded bg-bg px-1.5 py-0.5 font-mono text-xs">ollama pull llama3.2</code> and click
                “Discover runtimes”. LM Studio and llama.cpp servers on their default ports are detected too.
              </p>
            </div>
          )}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 xl:grid-cols-6">
            <Stat label="Runtimes online" icon={<Boxes />} value={`${data.providers.filter((p) => p.status === "online").length}/${data.providers.length}`} />
            <Stat label="Models available" icon={<Boxes />} value={data.models_available} />
            <Stat label="Agents" icon={<Bot />} value={data.agents.enabled} sub={`${data.agents.running} running`} />
            <Stat label="Active tasks" icon={<ListChecks />} value={data.tasks.active.length}
              sub={`${data.tasks.by_status.completed ?? 0} completed total`} />
            <Stat label="Pending approvals" icon={<ShieldAlert />} value={<span className={data.pending_approvals ? "text-warn" : ""}>{data.pending_approvals}</span>} />
            <Stat label="Memory records" icon={<Brain />} value={data.memory_records} />
          </div>

          <div className="mt-6 grid gap-6 xl:grid-cols-3">
            <Card className="xl:col-span-2">
              <CardHeader title="Running tasks" actions={<Link href="/tasks" className="text-xs text-accent hover:underline">All tasks</Link>} />
              {data.tasks.active.length === 0 ? (
                <Empty icon={<ListChecks />} title="No active tasks">Create one from the Tasks page.</Empty>
              ) : (
                <ul className="divide-y divide-line">
                  {data.tasks.active.map((t) => (
                    <li key={t.id}>
                      <Link href={`/tasks?id=${t.id}`} className="flex items-center gap-3 px-5 py-3 hover:bg-panel-2/50">
                        <span className="text-xs text-faint">#{t.id}</span>
                        <span className="flex-1 truncate text-sm">{t.objective}</span>
                        <StatusBadge status={t.status} />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card>
              <CardHeader title="Local runtimes" actions={<Link href="/models" className="text-xs text-accent hover:underline">Manage</Link>} />
              <ul className="divide-y divide-line">
                {data.providers.map((p) => (
                  <li key={p.id} className="flex items-center gap-3 px-5 py-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 text-sm">
                        {p.name}{p.kind === "test" && <Badge tone="accent">test</Badge>}
                      </div>
                      <div className="truncate font-mono text-[11px] text-faint">{p.base_url}</div>
                    </div>
                    <div className="text-right">
                      <StatusBadge status={p.status} />
                      <div className="mt-1 text-[11px] text-faint">{p.model_count} models</div>
                    </div>
                  </li>
                ))}
              </ul>
            </Card>

            <Card className="xl:col-span-2">
              <CardHeader title="Recent activity" actions={<Link href="/logs" className="text-xs text-accent hover:underline">Activity logs</Link>} />
              {data.recent_activity.length === 0 ? <Empty icon={<Activity />} title="No activity yet" /> : (
                <ul className="divide-y divide-line">
                  {data.recent_activity.map((l) => (
                    <li key={l.id} className="flex items-center gap-3 px-5 py-2.5 text-sm">
                      <Badge tone={l.level === "error" ? "bad" : l.level === "warning" ? "warn" : "neutral"} className="w-20 justify-center">{l.category}</Badge>
                      <span className="flex-1 truncate text-muted">{l.message}</span>
                      <span className="shrink-0 text-[11px] text-faint">{timeAgo(l.ts)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card>
              <CardHeader title="System health" />
              <CardBody className="space-y-2.5 text-sm">
                {[
                  ["Backend", <StatusBadge key="b" status="online" />],
                  ["Database", <StatusBadge key="d" status={data.system.database_ok ? "online" : "error"} />],
                  ["Version", data.system.version],
                  ["Uptime", uptime(data.system.uptime_seconds)],
                  ["Bound to", <span key="bind" className="font-mono text-xs">{data.system.bind}</span>],
                ].map(([k, v], i) => (
                  <div key={i} className="flex items-center justify-between gap-3">
                    <span className="text-muted">{k}</span><span className="text-right">{v}</span>
                  </div>
                ))}
                <div className="border-t border-line pt-2.5">
                  <div className="text-muted">Database file</div>
                  <div className="mt-0.5 break-all font-mono text-[11px] text-faint">{data.system.database}</div>
                </div>
              </CardBody>
            </Card>
          </div>
        </>
      )}
    </>
  );
}
