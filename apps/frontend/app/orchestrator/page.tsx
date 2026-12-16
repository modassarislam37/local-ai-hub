"use client";
import { ArrowDown, ArrowUp, Cloud, GitBranch, Pencil, Play, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { ModelOptions, useModelChoices } from "@/components/model-options";
import { Badge, StatusBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Select, Switch, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, type ModelRoute, type RouteTarget } from "@/lib/api";
import { cn } from "@/lib/utils";

type Draft = { name: string; description: string; strategy: "fallback" | "round_robin"; targets: RouteTarget[]; enabled: boolean };
const EMPTY: Draft = { name: "", description: "", strategy: "fallback", targets: [], enabled: true };
type TestResult = { ok: boolean; reply?: string; error?: string; duration_ms?: number;
  served_by?: { provider: string; model: string; fallback_index: number } };

function RouteEditor({ initial, id, onDone }: { initial: Draft; id: number | null; onDone: () => void }) {
  const [d, setD] = useState<Draft>(initial);
  const [pick, setPick] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const { models } = useModelChoices();
  const move = (i: number, dir: -1 | 1) => {
    const t = [...d.targets];
    [t[i], t[i + dir]] = [t[i + dir], t[i]];
    setD({ ...d, targets: t });
  };
  const add = () => {
    if (!pick) return;
    const [pid, ...n] = pick.split("::");
    setD({ ...d, targets: [...d.targets, { provider_id: pid ? Number(pid) : null, model: n.join("::") }] });
    setPick("");
  };
  const save = async () => {
    setErr(null);
    const body = { ...d, targets: d.targets.map((t) => ({ provider_id: t.provider_id, model: t.model })) };
    try { if (id) await patch(`/api/routes/${id}`, body); else await post("/api/routes", body); onDone(); }
    catch (e) { setErr((e as Error).message); }
  };
  const label = (t: RouteTarget) => {
    const m = models.find((x) => x.name === t.model && (t.provider_id == null || x.provider_id === t.provider_id));
    return { provider: m?.provider_name ?? t.provider_name ?? "any provider", cloud: m?.is_cloud ?? t.is_cloud };
  };
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Route name" hint="Apps request this as the model name, e.g. model=&quot;smart&quot;.">
          <Input value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} placeholder="smart" className="font-mono" />
        </Field>
        <Field label="Strategy">
          <Select value={d.strategy} onChange={(e) => setD({ ...d, strategy: e.target.value as Draft["strategy"] })}>
            <option value="fallback">Fallback: use the first, switch on failure</option>
            <option value="round_robin">Round robin: spread load across targets</option>
          </Select>
        </Field>
      </div>
      <Field label="Description"><Textarea rows={2} value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} placeholder="Best available model: Claude first, local Qwen if offline" /></Field>
      <div>
        <div className="mb-2 text-xs font-medium text-muted">Targets, in priority order</div>
        <ol className="space-y-1.5">
          {d.targets.map((t, i) => {
            const l = label(t);
            return (
              <li key={i} className="flex items-center gap-2 rounded-lg border border-line bg-bg px-3 py-2">
                <span className="w-5 text-xs text-faint">{i + 1}</span>
                <span className="font-mono text-sm">{t.model}</span>
                <span className="text-xs text-faint">{l.provider}</span>
                {l.cloud && <Badge tone="info"><Cloud className="size-3" />cloud</Badge>}
                <div className="ml-auto flex">
                  <Button size="icon" variant="ghost" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move up"><ArrowUp /></Button>
                  <Button size="icon" variant="ghost" disabled={i === d.targets.length - 1} onClick={() => move(i, 1)} aria-label="Move down"><ArrowDown /></Button>
                  <Button size="icon" variant="ghost" onClick={() => setD({ ...d, targets: d.targets.filter((_, j) => j !== i) })} aria-label="Remove"><X /></Button>
                </div>
              </li>
            );
          })}
        </ol>
        <div className="mt-2 flex gap-2">
          <Select value={pick} onChange={(e) => setPick(e.target.value)}>
            <option value="">Add a model…</option>
            <ModelOptions models={models} routes={[]} />
          </Select>
          <Button variant="secondary" onClick={add} disabled={!pick}><Plus />Add</Button>
        </div>
      </div>
      <ErrorNote>{err}</ErrorNote>
      <div className="flex justify-end gap-2 border-t border-line pt-4">
        <Button variant="secondary" onClick={onDone}>Cancel</Button>
        <Button onClick={save} disabled={!d.name.trim() || !d.targets.length}>{id ? "Save route" : "Create route"}</Button>
      </div>
    </div>
  );
}

export default function OrchestratorPage() {
  const routes = useResource(() => get<ModelRoute[]>("/api/routes"), [], ["provider."]);
  const [editing, setEditing] = useState<{ id: number | null; draft: Draft } | null>(null);
  const [tests, setTests] = useState<Record<number, TestResult | "running">>({});
  const [err, setErr] = useState<string | null>(null);
  const run = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); routes.reload(); } catch (e) { setErr((e as Error).message); } };
  const test = async (r: ModelRoute) => {
    setTests((t) => ({ ...t, [r.id]: "running" }));
    const res = await post<TestResult>(`/api/routes/${r.id}/test`, {});
    setTests((t) => ({ ...t, [r.id]: res }));
  };

  return (
    <>
      <PageHeader title="Orchestrator"
        description="Combine local and cloud models (Claude, GPT, Qwen, Gemini, Ollama…) into routes. Apps, agents, chat and tasks can use a route like a single model."
        actions={<Button onClick={() => setEditing({ id: null, draft: EMPTY })}><Plus />New route</Button>} />
      <ErrorNote className="mb-4">{err}</ErrorNote>
      <div className="mb-6 grid gap-3 md:grid-cols-3">
        {[["Fallback chains", "Claude → GPT → local Qwen. If a provider is down, out of credit or rate-limited, the next one answers."],
          ["Round robin", "Spread requests across several models or machines to share the load."],
          ["One name everywhere", "Use a route name in the API (model=\"smart\"), as an agent's model, in chat or in tasks."]].map(([t, d]) => (
          <div key={t} className="rounded-xl border border-line bg-panel p-4"><div className="text-sm font-medium">{t}</div><p className="mt-1 text-xs text-muted">{d}</p></div>
        ))}
      </div>
      {routes.data?.length === 0 && <Card><Empty icon={<GitBranch />} title="No routes yet">Create a route to orchestrate several models behind one name.</Empty></Card>}
      <div className="grid gap-4 xl:grid-cols-2">
        {routes.data?.map((r) => {
          const t = tests[r.id];
          return (
            <Card key={r.id} className={r.enabled ? "" : "opacity-60"}>
              <CardHeader
                title={<span className="flex items-center gap-2"><GitBranch className="size-4 text-accent" /><span className="font-mono">{r.name}</span>
                  <Badge tone={r.strategy === "fallback" ? "accent" : "info"}>{r.strategy === "fallback" ? "fallback" : "round robin"}</Badge></span>}
                description={r.description || undefined}
                actions={<Switch checked={r.enabled} onChange={(v) => run(() => patch(`/api/routes/${r.id}`, { enabled: v }))} label="Enabled" />} />
              <CardBody className="space-y-3">
                <ol className="space-y-1">
                  {r.targets.map((x, i) => (
                    <li key={i} className="flex items-center gap-2 text-sm">
                      <span className="w-4 text-xs text-faint">{i + 1}</span>
                      <span className="font-mono">{x.model}</span>
                      <span className="text-xs text-faint">{x.provider_name ?? "not found"}</span>
                      {x.is_cloud && <Badge tone="info"><Cloud className="size-3" />cloud</Badge>}
                      <span className="ml-auto"><StatusBadge status={x.status ?? "unknown"} /></span>
                    </li>
                  ))}
                </ol>
                {t && (
                  <div className={cn("rounded-md border px-3 py-2 text-xs", t === "running" ? "border-line text-muted" : t.ok ? "border-ok/30 bg-ok/5" : "border-bad/30 bg-bad/5 text-bad")}>
                    {t === "running" ? "Sending a test prompt…" : t.ok ? (
                      <>
                        <div className="text-ok">Answered by <span className="font-mono">{t.served_by?.model}</span> ({t.served_by?.provider}) in {t.duration_ms} ms
                          {!!t.served_by?.fallback_index && <> after {t.served_by.fallback_index} fallback{t.served_by.fallback_index > 1 ? "s" : ""}</>}</div>
                        <div className="mt-1 text-muted">“{t.reply}”</div>
                      </>
                    ) : t.error}
                  </div>
                )}
                <div className="flex gap-2">
                  <Button size="sm" variant="secondary" onClick={() => test(r)} disabled={t === "running"}><Play />Test route</Button>
                  <Button size="sm" variant="ghost" onClick={() => setEditing({ id: r.id, draft: { name: r.name, description: r.description, strategy: r.strategy, targets: r.targets, enabled: r.enabled } })}><Pencil />Edit</Button>
                  <Button size="sm" variant="ghost" className="ml-auto" onClick={() => run(() => del(`/api/routes/${r.id}`))} aria-label="Delete route"><Trash2 /></Button>
                </div>
              </CardBody>
            </Card>
          );
        })}
      </div>
      <Dialog open={!!editing} onClose={() => setEditing(null)} title={editing?.id ? "Edit route" : "New route"} wide>
        {editing && <RouteEditor id={editing.id} initial={editing.draft} onDone={() => { setEditing(null); routes.reload(); }} />}
      </Dialog>
    </>
  );
}
