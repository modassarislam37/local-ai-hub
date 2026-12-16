"use client";
import { FolderLock, Plus, Terminal, Trash2, Wrench } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge, StatusBadge, toneFor } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Input, Select, Switch } from "@/components/ui/form";
import { Empty, ErrorNote, PageHeader, Table } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, type Policy, type ToolDef, type ToolExecution } from "@/lib/api";
import { timeAgo } from "@/lib/utils";

export default function ToolsPage() {
  const tools = useResource(() => get<ToolDef[]>("/api/tools"), []);
  const perms = useResource(() => get<{ directories: Policy[]; commands: Policy[] }>("/api/permissions"), []);
  const execs = useResource(() => get<ToolExecution[]>("/api/tools/executions?limit=50"), [], ["log."]);
  const [dir, setDir] = useState("");
  const [access, setAccess] = useState("read");
  const [cmd, setCmd] = useState("");
  const [err, setErr] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); perms.reload(); tools.reload(); } catch (e) { setErr((e as Error).message); }
  };

  return (
    <>
      <PageHeader title="Tools" description="What agents may do, where, and a record of everything they did." />
      <ErrorNote className="mb-4">{err}</ErrorNote>
      <div className="grid gap-6 xl:grid-cols-2">
        <Card>
          <CardHeader title={<span className="flex items-center gap-2"><FolderLock className="size-4 text-accent" />Approved directories</span>}
            description="Agents can only touch files inside these folders. Paths are resolved (incl. symlinks) before every access." />
          <CardBody className="space-y-3">
            <div className="flex gap-2">
              <Input placeholder="/Users/you/Documents/research" value={dir} onChange={(e) => setDir(e.target.value)} className="font-mono text-xs" />
              <Select className="w-36" value={access} onChange={(e) => setAccess(e.target.value)}>
                <option value="read">read only</option><option value="readwrite">read & write</option>
              </Select>
              <Button onClick={() => run(async () => { await post("/api/permissions/directories", { path: dir, access }); setDir(""); })} disabled={!dir}><Plus />Add</Button>
            </div>
            {perms.data?.directories.length === 0 && <p className="text-xs text-warn">No directories approved — file tools will refuse every path.</p>}
            <ul className="divide-y divide-line rounded-lg border border-line">
              {perms.data?.directories.map((d) => (
                <li key={d.id} className="flex items-center gap-2 px-3 py-2">
                  <span className="flex-1 truncate font-mono text-xs">{d.value}</span>
                  <Badge tone={d.access === "readwrite" ? "warn" : "ok"}>{d.access}</Badge>
                  <Button size="icon" variant="ghost" onClick={() => run(() => del(`/api/permissions/${d.id}`))} title="Remove"><Trash2 /></Button>
                </li>
              ))}
            </ul>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title={<span className="flex items-center gap-2"><Terminal className="size-4 text-accent" />Command allowlist</span>}
            description="run_command executes only these programs, without a shell, inside approved directories." />
          <CardBody className="space-y-3">
            <div className="flex gap-2">
              <Input placeholder="executable name, e.g. pdftotext" value={cmd} onChange={(e) => setCmd(e.target.value)} className="font-mono text-xs" />
              <Button onClick={() => run(async () => { await post("/api/permissions/commands", { command: cmd }); setCmd(""); })} disabled={!cmd}><Plus />Allow</Button>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {perms.data?.commands.map((c) => (
                <span key={c.id} className="inline-flex items-center gap-1 rounded-md border border-line bg-panel-2 py-0.5 pr-1 pl-2 font-mono text-xs">
                  {c.value}
                  <button className="cursor-pointer text-faint hover:text-bad" onClick={() => run(() => del(`/api/permissions/${c.id}`))} aria-label={`Remove ${c.value}`}>×</button>
                </span>
              ))}
            </div>
          </CardBody>
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader title={<span className="flex items-center gap-2"><Wrench className="size-4 text-accent" />Available tools</span>}
          description="Disabled tools are denied for every agent. Risk level drives approval rules in controlled mode." />
        <Table>
          <thead><tr><th>Tool</th><th>Description</th><th>Risk</th><th>Side effects</th><th>Timeout</th><th>Enabled</th></tr></thead>
          <tbody>
            {tools.data?.map((t) => (
              <tr key={t.name}>
                <td className="font-mono text-xs">{t.name}</td>
                <td className="text-muted">{t.description}</td>
                <td><Badge tone={toneFor(t.risk_level)}>{t.risk_level}</Badge></td>
                <td className="text-muted">{t.mutating ? "yes" : "no"}</td>
                <td className="text-muted">{t.timeout_seconds}s</td>
                <td><Switch checked={t.enabled} onChange={(v) => run(() => patch(`/api/tools/${t.name}`, { enabled: v }))} label={`Enable ${t.name}`} /></td>
              </tr>
            ))}
          </tbody>
        </Table>
      </Card>

      <Card className="mt-6">
        <CardHeader title="Execution history" description="Every tool call, including denied ones." />
        {!execs.data?.length ? <Empty title="No tool executions yet" /> : (
          <Table>
            <thead><tr><th>When</th><th>Tool</th><th>Status</th><th>Authorised by</th><th>Arguments</th><th>Task</th><th>Duration</th></tr></thead>
            <tbody>
              {execs.data.map((e) => (
                <tr key={e.id}>
                  <td className="text-xs whitespace-nowrap text-faint">{timeAgo(e.created_at)}</td>
                  <td className="font-mono text-xs">{e.tool_name}</td>
                  <td><StatusBadge status={e.status} /></td>
                  <td className="max-w-48 truncate text-xs text-muted" title={e.error ?? e.decision}>{e.status === "denied" ? e.error : e.decision}</td>
                  <td className="max-w-72 truncate font-mono text-[11px] text-muted" title={JSON.stringify(e.args)}>{JSON.stringify(e.args)}</td>
                  <td className="text-xs">{e.task_id ? <Link className="text-accent hover:underline" href={`/tasks?id=${e.task_id}`}>#{e.task_id}</Link> : "—"}</td>
                  <td className="text-xs text-muted tabular-nums">{e.duration_ms != null ? `${e.duration_ms.toFixed(0)} ms` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  );
}
