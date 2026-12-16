"use client";
import { Bot, KeyRound, Pencil, Play, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { NewKeyBanner } from "@/components/api-key";
import { ModelOptions, useModelChoices } from "@/components/model-options";
import { Badge, StatusBadge, toneFor } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Switch, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, type Agent, type ApiKey, type Model, type Policy, type ToolDef } from "@/lib/api";

type Draft = Omit<Agent, "id" | "status" | "ready" | "readiness" | "created_at" | "updated_at">;

const EMPTY: Draft = {
  name: "", description: "", role: "", system_prompt: "", provider_id: null, model_name: null, temperature: 0.3,
  max_tokens: null, tools: ["list_approved_directories", "list_directory", "read_file"], preapproved_tools: [],
  allowed_directories: [], autonomy_mode: null, memory_enabled: true, memory_window: 20, execution_mode: "interactive",
  max_steps: 12, enabled: true,
};

function toDraft(a: Agent): Draft {
  const out = { ...EMPTY };
  for (const k of Object.keys(EMPTY) as (keyof Draft)[]) (out as Record<string, unknown>)[k] = a[k];
  return out;
}

function AgentEditor({ initial, id, onClose, onSaved }: { initial: Draft; id: number | null; onClose: () => void; onSaved: () => void }) {
  const [d, setD] = useState<Draft>(initial);
  const [err, setErr] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const tools = useResource(() => get<ToolDef[]>("/api/tools"), []);
  const choices = useModelChoices();
  const models = { data: choices.models };
  const perms = useResource(() => get<{ directories: Policy[] }>("/api/permissions"), []);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }));

  const toggleTool = (name: string, on: boolean) => setD((x) => ({
    ...x, tools: on ? [...x.tools, name] : x.tools.filter((t) => t !== name),
    preapproved_tools: on ? x.preapproved_tools : x.preapproved_tools.filter((t) => t !== name),
  }));
  const togglePre = (name: string, on: boolean) => setD((x) => ({
    ...x, preapproved_tools: on ? [...x.preapproved_tools, name] : x.preapproved_tools.filter((t) => t !== name),
  }));

  const save = async () => {
    setSaving(true); setErr(null);
    try {
      if (id) await patch(`/api/agents/${id}`, d); else await post("/api/agents", d);
      onSaved();
    } catch (e) { setErr((e as Error).message); } finally { setSaving(false); }
  };

  return (
    <div className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Name"><Input value={d.name} onChange={(e) => set("name", e.target.value)} placeholder="Research Assistant" /></Field>
        <Field label="Role"><Input value={d.role} onChange={(e) => set("role", e.target.value)} placeholder="a meticulous research analyst" /></Field>
      </div>
      <Field label="Description" hint="Used to pick this agent automatically for matching tasks.">
        <Input value={d.description} onChange={(e) => set("description", e.target.value)} />
      </Field>
      <Field label="System instructions">
        <Textarea rows={5} value={d.system_prompt} onChange={(e) => set("system_prompt", e.target.value)} placeholder="You summarise documents. Always cite file names…" />
      </Field>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Model" className="sm:col-span-2">
          <Select value={d.model_name ? `${d.provider_id ?? ""}::${d.model_name}` : ""} onChange={(e) => {
            const [pid, ...n] = e.target.value.split("::");
            setD((x) => ({ ...x, provider_id: pid ? Number(pid) : null, model_name: n.join("::") || null }));
          }}>
            <option value="">Use default model</option>
            <ModelOptions models={choices.models} routes={choices.routes} />
            {d.model_name && !models.data?.some((m) => m.name === d.model_name) && !choices.routes.some((r) => r.name === d.model_name) && <option value={`${d.provider_id ?? ""}::${d.model_name}`}>{d.model_name} (unavailable)</option>}
          </Select>
        </Field>
        <Field label={`Temperature: ${d.temperature.toFixed(2)}`}>
          <input type="range" min={0} max={1.5} step={0.05} value={d.temperature} onChange={(e) => set("temperature", Number(e.target.value))} className="mt-2 w-full accent-[var(--color-accent)]" />
        </Field>
      </div>

      <div>
        <div className="mb-2 text-xs font-medium text-muted">Tools <span className="text-faint">— "auto" lets the tool run without approval in controlled/restricted mode</span></div>
        <div className="divide-y divide-line rounded-lg border border-line">
          {tools.data?.map((t) => {
            const on = d.tools.includes(t.name);
            return (
              <div key={t.name} className="flex items-center gap-3 px-3 py-2">
                <Checkbox checked={on} onChange={(v) => toggleTool(t.name, v)}><span className="font-mono text-xs">{t.name}</span></Checkbox>
                <Badge tone={toneFor(t.risk_level)}>{t.risk_level}</Badge>
                <span className="hidden flex-1 truncate text-xs text-faint md:block">{t.description}</span>
                <label className="ml-auto flex items-center gap-1.5 text-xs text-muted">
                  auto <Switch checked={d.preapproved_tools.includes(t.name)} disabled={!on} onChange={(v) => togglePre(t.name, v)} />
                </label>
              </div>
            );
          })}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Autonomy mode">
          <Select value={d.autonomy_mode ?? ""} onChange={(e) => set("autonomy_mode", (e.target.value || null) as Draft["autonomy_mode"])}>
            <option value="">Inherit global setting</option>
            <option value="supervised">Supervised — approve everything</option>
            <option value="controlled">Controlled autonomy</option>
            <option value="restricted">Restricted autonomy</option>
          </Select>
        </Field>
        <Field label="Max tool calls per task"><Input type="number" min={1} max={50} value={d.max_steps} onChange={(e) => set("max_steps", Number(e.target.value))} /></Field>
        <Field label="Max tokens per reply"><Input type="number" min={1} placeholder="model default" value={d.max_tokens ?? ""} onChange={(e) => set("max_tokens", e.target.value ? Number(e.target.value) : null)} /></Field>
      </div>

      <Field label="Directory boundaries" hint="Leave all unchecked to allow every globally approved directory. Agents can only narrow access, never widen it.">
        <div className="space-y-1.5 rounded-lg border border-line p-3">
          {perms.data?.directories.length ? perms.data.directories.map((p) => (
            <Checkbox key={p.id} checked={d.allowed_directories.includes(p.value)}
              onChange={(v) => set("allowed_directories", v ? [...d.allowed_directories, p.value] : d.allowed_directories.filter((x) => x !== p.value))}>
              <span className="font-mono text-xs">{p.value}</span> <Badge>{p.access}</Badge>
            </Checkbox>
          )) : <p className="text-xs text-faint">No approved directories yet — add them on the Tools page.</p>}
        </div>
      </Field>

      <div className="grid gap-4 sm:grid-cols-3">
        <label className="flex items-center justify-between rounded-lg border border-line px-3 py-2 text-sm">Memory enabled<Switch checked={d.memory_enabled} onChange={(v) => set("memory_enabled", v)} /></label>
        <Field label="Chat context window (messages)"><Input type="number" min={0} max={200} value={d.memory_window} onChange={(e) => set("memory_window", Number(e.target.value))} /></Field>
        <label className="flex items-center justify-between rounded-lg border border-line px-3 py-2 text-sm">Enabled<Switch checked={d.enabled} onChange={(v) => set("enabled", v)} /></label>
      </div>

      <ErrorNote>{err}</ErrorNote>
      <div className="flex justify-end gap-2 border-t border-line pt-4">
        <Button variant="secondary" onClick={onClose}>Cancel</Button>
        <Button onClick={save} disabled={saving || !d.name.trim()}>{id ? "Save changes" : "Create agent"}</Button>
      </div>
    </div>
  );
}

export default function AgentsPage() {
  const agents = useResource(() => get<Agent[]>("/api/agents"), [], ["task."]);
  const [editing, setEditing] = useState<{ id: number | null; draft: Draft } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [newApi, setNewApi] = useState<ApiKey | null>(null);

  const createApi = async (a: Agent) => {
    setErr(null);
    try { setNewApi(await post<ApiKey>(`/api/api-keys/connect-agent/${a.id}`, {})); } catch (e) { setErr((e as Error).message); }
  };
  const toggle = async (a: Agent, enabled: boolean) => {
    try { await patch(`/api/agents/${a.id}`, { enabled }); agents.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const remove = async (a: Agent) => {
    try { await del(`/api/agents/${a.id}`); agents.reload(); } catch (e) { setErr((e as Error).message); }
  };

  return (
    <>
      <PageHeader title="Agents" description="Specialist agents with their own instructions, model, tools and permission boundaries."
        actions={<Button onClick={() => setEditing({ id: null, draft: EMPTY })}><Plus />New agent</Button>} />
      <ErrorNote className="mb-4">{err ?? agents.error}</ErrorNote>
      {agents.data?.length === 0 && <Card><Empty icon={<Bot />} title="No agents yet" /></Card>}
      <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-3">
        {agents.data?.map((a) => (
          <Card key={a.id} className={a.enabled ? "" : "opacity-60"}>
            <div className="flex items-start gap-3 p-5">
              <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-accent/15 text-accent"><Bot className="size-4.5" /></div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <h3 className="truncate font-semibold">{a.name}</h3>
                  <StatusBadge status={a.status} />
                </div>
                <p className="mt-0.5 text-xs text-muted">{a.role || "no role set"}</p>
                {a.description && <p className="mt-2 line-clamp-2 text-sm text-muted">{a.description}</p>}
              </div>
              <Switch checked={a.enabled} onChange={(v) => toggle(a, v)} label="Enabled" />
            </div>
            <div className="space-y-2 border-t border-line px-5 py-3 text-xs">
              <div className="flex justify-between gap-2"><span className="text-faint">Model</span><span className="truncate font-mono">{a.model_name ?? "default"}</span></div>
              <div className="flex justify-between gap-2"><span className="text-faint">Autonomy</span>{a.autonomy_mode ? <Badge tone={toneFor(a.autonomy_mode)}>{a.autonomy_mode}</Badge> : <span className="text-muted">global</span>}</div>
              <div className="flex flex-wrap gap-1">{a.tools.map((t) => <Badge key={t} tone={a.preapproved_tools.includes(t) ? "accent" : "neutral"}>{t}</Badge>)}</div>
              {!a.ready && <p className="text-warn">{a.readiness}</p>}
            </div>
            <div className="flex gap-2 border-t border-line px-5 py-3">
              <Link href={`/tasks?agent=${a.id}`}><Button size="sm" variant="secondary" disabled={!a.enabled}><Play />Run task</Button></Link>
              <Button size="sm" variant="ghost" onClick={() => createApi(a)} disabled={!a.enabled} title="Create an API key that answers as this agent"><KeyRound />Create API</Button>
              <Button size="sm" variant="ghost" onClick={() => setEditing({ id: a.id, draft: toDraft(a) })}><Pencil />Edit</Button>
              <Button size="sm" variant="ghost" className="ml-auto" onClick={() => remove(a)} title="Delete agent"><Trash2 /></Button>
            </div>
          </Card>
        ))}
      </div>
      <Dialog open={!!newApi} onClose={() => setNewApi(null)} title="Your agent's new API" wide>
        {newApi && <>
          <NewKeyBanner api={newApi} onDone={() => setNewApi(null)} />
          <p className="text-xs text-muted">Manage it, see its private data or merge it into the Local Mind on <Link className="text-accent underline" href="/gateway">My APIs</Link>.</p>
        </>}
      </Dialog>
      <Dialog open={!!editing} onClose={() => setEditing(null)} title={editing?.id ? "Edit agent" : "New agent"} wide>
        {editing && <AgentEditor key={editing.id ?? "new"} id={editing.id} initial={editing.draft}
          onClose={() => setEditing(null)} onSaved={() => { setEditing(null); agents.reload(); }} />}
      </Dialog>
    </>
  );
}
