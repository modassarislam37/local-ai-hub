"use client";
import { Bot, KeyRound, Play, Plus, Trash2, Zap } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { ResultView, runCommand, type RunResult } from "@/components/command-center";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Input, Switch } from "@/components/ui/form";
import { Empty } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, type Agent, type ApiKey } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";

/** Agents and their APIs, manageable right from the dashboard. Every button runs a command-center command. */
export function DashboardManage({ version }: { version: number }) {
  const agents = useResource(() => get<Agent[]>("/api/agents"), [version], ["agent."]);
  const apis = useResource(() => get<ApiKey[]>("/api/api-keys"), [version]);
  const [result, setResult] = useState<RunResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [draft, setDraft] = useState({ name: "", role: "", create_api: true });

  const run = async (id: string, command: string, args: Record<string, unknown>) => {
    setBusy(id);
    try { setResult(await runCommand(command, args)); }
    catch (e) { setResult({ ok: false, command, message: (e as Error).message }); }
    finally { setBusy(null); agents.reload(); apis.reload(); }
  };
  const apisFor = (a: Agent) => apis.data?.filter((k) => k.agent_id === a.id) ?? [];

  return (
    <div className="mb-6 space-y-3">
      {result && <div className="flex items-start gap-2"><div className="flex-1"><ResultView r={result} /></div>
        <Button size="sm" variant="ghost" onClick={() => setResult(null)}>Close</Button></div>}
      <div className="grid gap-6 xl:grid-cols-2">
        <Card>
          <CardHeader title="Agents" description="Connect any agent to a new API in one click."
            actions={<Link href="/agents" className="text-xs text-accent hover:underline">Full editor</Link>} />
          <ul className="max-h-96 divide-y divide-line overflow-y-auto">
            {agents.data?.map((a) => (
              <li key={a.id} className={cn("flex items-center gap-3 px-5 py-2.5", !a.enabled && "opacity-60")}>
                <Bot className="size-4 shrink-0 text-accent" />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium">{a.name}</div>
                  <div className="truncate text-[11px] text-faint">{a.model_name ?? "default model"} · {apisFor(a).length} API{apisFor(a).length === 1 ? "" : "s"}</div>
                </div>
                <Button size="sm" variant="secondary" disabled={!a.enabled || busy === `c${a.id}`}
                  onClick={() => run(`c${a.id}`, "api.connect_agent", { agent: a.name })}><Zap />Create API</Button>
                <Link href={`/tasks?agent=${a.id}`} title="Run a task"><Button size="icon" variant="ghost" disabled={!a.enabled}><Play /></Button></Link>
                <Switch checked={a.enabled} onChange={(v) => run(`e${a.id}`, "agent.update", { agent: a.name, enabled: v })} label={`Enable ${a.name}`} />
              </li>
            ))}
          </ul>
          <CardBody className="space-y-2 border-t border-line">
            <div className="flex gap-2">
              <Input placeholder="New agent name" value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
              <Input placeholder="Role (optional)" value={draft.role} onChange={(e) => setDraft({ ...draft, role: e.target.value })} />
            </div>
            <div className="flex items-center justify-between gap-2">
              <Checkbox checked={draft.create_api} onChange={(v) => setDraft({ ...draft, create_api: v })}>Also create its API</Checkbox>
              <Button size="sm" disabled={!draft.name.trim() || busy === "new"} onClick={async () => {
                await run("new", "agent.create", { name: draft.name.trim(), role: draft.role, create_api: draft.create_api });
                setDraft({ name: "", role: "", create_api: true });
              }}><Plus />Create agent</Button>
            </div>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="APIs" description="Each API's data is private to it."
            actions={<Link href="/gateway" className="text-xs text-accent hover:underline">Details & code</Link>} />
          {!apis.data?.length ? <Empty icon={<KeyRound />} title="No APIs yet">Click Create API next to an agent.</Empty> : (
            <ul className="max-h-[30rem] divide-y divide-line overflow-y-auto">
              {apis.data.map((k) => (
                <li key={k.id} className={cn("px-5 py-2.5", !k.enabled && "opacity-60")}>
                  <div className="flex items-center gap-2">
                    <span className="truncate text-sm font-medium">{k.name}</span>
                    <code className="font-mono text-[11px] text-faint">{k.prefix}…</code>
                    <div className="ml-auto flex items-center gap-2">
                      <Switch checked={k.enabled} onChange={(v) => run(`a${k.id}`, v ? "api.enable" : "api.disable", { api: k.prefix })} label={`Enable ${k.name}`} />
                      <Button size="icon" variant="ghost" title="Revoke and delete its data" onClick={() => {
                        if (confirm(`Revoke "${k.name}"? Its key stops working and its private data is deleted.`)) run(`r${k.id}`, "api.revoke", { api: k.prefix });
                      }}><Trash2 /></Button>
                    </div>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-faint">
                    {k.agent_name ? <Badge tone="accent">{k.agent_name}</Badge> : <Badge>{k.agent_id ? "agent deleted" : "model access"}</Badge>}
                    <span>{k.conversation_count} sessions · {k.memory_count} memories · {k.request_count} requests · {timeAgo(k.last_used_at)}</span>
                    <label className="ml-auto flex items-center gap-1.5">reads Mind
                      <Switch checked={k.use_mind} onChange={(v) => run(`m${k.id}`, "api.update", { api: k.prefix, use_mind: v })} label="Read the Local Mind" /></label>
                    <button className="cursor-pointer text-accent hover:underline" onClick={() => run(`g${k.id}`, "mind.merge", { apis: [k.prefix] })}>merge into Mind</button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
