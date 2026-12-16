"use client";
import { Brain, Plus, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, post, qs, type Agent, type MemoryRecord } from "@/lib/api";
import { cn, formatTime, timeAgo } from "@/lib/utils";

const KINDS = ["knowledge", "preference", "agent", "task", "execution", "conversation"];
const KIND_HELP: Record<string, string> = {
  knowledge: "Facts retrieved when relevant", preference: "Always included in every prompt",
  agent: "Private to one agent", task: "Outcomes of finished tasks", execution: "Verified execution records",
  conversation: "Messages saved from chat",
};

export default function MemoryPage() {
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [agentId, setAgentId] = useState("");
  const agents = useResource(() => get<Agent[]>("/api/agents"), []);
  const stats = useResource(() => get<Record<string, number>>("/api/memory/stats"), [], ["memory."]);
  const records = useResource(() => get<MemoryRecord[]>(`/api/memory${qs({ q, kind, agent_id: agentId })}`), [q, kind, agentId], ["memory."]);
  const [selected, setSelected] = useState<MemoryRecord | null>(null);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ kind: "knowledge", title: "", content: "", importance: 1, agent_id: "" });
  const [err, setErr] = useState<string | null>(null);
  const agentName = (id: number | null) => agents.data?.find((a) => a.id === id)?.name;

  const add = async () => {
    setErr(null);
    try {
      await post("/api/memory", { ...form, agent_id: form.agent_id ? Number(form.agent_id) : null });
      setAdding(false); setForm({ ...form, title: "", content: "" }); records.reload(); stats.reload();
    } catch (e) { setErr((e as Error).message); }
  };
  const remove = async (r: MemoryRecord) => {
    await del(`/api/memory/${r.id}`);
    setSelected(null); records.reload(); stats.reload();
  };

  return (
    <>
      <PageHeader title="Memory" description="Durable memory stored in SQLite and retrieved by full-text relevance (BM25), importance and recency."
        actions={<Button onClick={() => setAdding(true)}><Plus />Add memory</Button>} />
      <div className="mb-4 grid grid-cols-3 gap-2 md:grid-cols-6">
        {KINDS.map((k) => (
          <button key={k} onClick={() => setKind(kind === k ? "" : k)}
            className={cn("cursor-pointer rounded-lg border px-3 py-2 text-left transition-colors", kind === k ? "border-accent bg-accent/10" : "border-line bg-panel hover:border-line-strong")}>
            <div className="text-lg font-semibold tabular-nums">{stats.data?.[k] ?? 0}</div>
            <div className="text-xs capitalize text-muted">{k}</div>
          </button>
        ))}
      </div>
      <div className="mb-4 flex gap-2">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-faint" />
          <Input className="pl-8" placeholder="Search memory (keywords)…" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <Select className="w-56" value={agentId} onChange={(e) => setAgentId(e.target.value)}>
          <option value="">All agents & global</option>
          {agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </Select>
      </div>
      <ErrorNote className="mb-4">{records.error}</ErrorNote>
      <Card>
        {!records.data?.length ? <Empty icon={<Brain />} title={q ? "No matching memories" : "No memories yet"}>Memories are created when you save chat messages, add them here, or when tasks finish.</Empty> : (
          <ul className="divide-y divide-line">
            {records.data.map((r) => (
              <li key={r.id}>
                <button onClick={() => setSelected(r)} className="flex w-full cursor-pointer items-start gap-3 px-5 py-3 text-left hover:bg-panel-2/50">
                  <Badge tone={r.kind === "preference" ? "accent" : r.kind === "task" || r.kind === "execution" ? "info" : "neutral"} className="mt-0.5 w-24 justify-center">{r.kind}</Badge>
                  <div className="min-w-0 flex-1">
                    {r.title && <div className="truncate text-sm font-medium">{r.title}</div>}
                    <div className="line-clamp-2 text-sm text-muted">{r.content}</div>
                    <div className="mt-1 flex gap-3 text-[11px] text-faint">
                      <span>{agentName(r.agent_id) ?? "global"}</span>
                      {r.task_id && <span>task #{r.task_id}</span>}
                      <span>used {r.access_count}×</span>
                      {r.score != null && <span>score {r.score}</span>}
                    </div>
                  </div>
                  <span className="shrink-0 text-[11px] text-faint">{timeAgo(r.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Dialog open={!!selected} onClose={() => setSelected(null)} title={`Memory #${selected?.id}`} wide>
        {selected && (
          <div className="space-y-4 text-sm">
            <div className="flex flex-wrap gap-2"><Badge>{selected.kind}</Badge><Badge>importance {selected.importance}</Badge><Badge>source: {selected.source}</Badge>
              {selected.api_key_id != null && <Badge tone="warn">private to API #{selected.api_key_id}</Badge>}
              {selected.source === "mind" && <Badge tone="accent">Local Mind</Badge>}</div>
            {selected.title && <h3 className="font-medium">{selected.title}</h3>}
            <div className="max-h-96 overflow-auto rounded-md border border-line bg-bg p-3 whitespace-pre-wrap">{selected.content}</div>
            <div className="grid grid-cols-2 gap-2 text-xs text-muted">
              <div>Agent: {agentName(selected.agent_id) ?? "global"}</div>
              <div>Task: {selected.task_id ? <Link className="text-accent hover:underline" href={`/tasks?id=${selected.task_id}`}>#{selected.task_id}</Link> : "—"}</div>
              <div>Created: {formatTime(selected.created_at)}</div>
              <div>Last used: {formatTime(selected.last_accessed_at)} ({selected.access_count}×)</div>
            </div>
            <div className="flex justify-end"><Button variant="danger" onClick={() => remove(selected)}><Trash2 />Delete permanently</Button></div>
          </div>
        )}
      </Dialog>

      <Dialog open={adding} onClose={() => setAdding(false)} title="Add memory">
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Type" hint={KIND_HELP[form.kind]}>
              <Select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
                {["knowledge", "preference", "agent"].map((k) => <option key={k} value={k}>{k}</option>)}
              </Select>
            </Field>
            <Field label="Scope">
              <Select value={form.agent_id} onChange={(e) => setForm({ ...form, agent_id: e.target.value })}>
                <option value="">Global</option>
                {agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
              </Select>
            </Field>
          </div>
          <Field label="Title (optional)"><Input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} /></Field>
          <Field label="Content"><Textarea rows={5} value={form.content} onChange={(e) => setForm({ ...form, content: e.target.value })} /></Field>
          <Field label={`Importance: ${form.importance}`}><input type="range" min={1} max={5} value={form.importance} onChange={(e) => setForm({ ...form, importance: Number(e.target.value) })} className="w-full accent-[var(--color-accent)]" /></Field>
          <ErrorNote>{err}</ErrorNote>
          <div className="flex justify-end gap-2"><Button variant="secondary" onClick={() => setAdding(false)}>Cancel</Button><Button onClick={add} disabled={!form.content.trim()}>Save</Button></div>
        </div>
      </Dialog>
    </>
  );
}
