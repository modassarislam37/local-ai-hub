"use client";
import { Brain, Download, FlaskConical, GitMerge, Network, Plus, RotateCcw, Square, Trash2, Wand2 } from "lucide-react";
import { useMemo, useState } from "react";
import { ModelOptions, splitChoice, useModelChoices } from "@/components/model-options";
import { Badge, StatusBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/form";
import { Empty, ErrorNote, Json, PageHeader, Stat } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import {
  del, get, post, type ApiKey, type Conversation, type MemoryRecord, type MindJob, type MindStatus,
} from "@/lib/api";
import { formatTime, timeAgo } from "@/lib/utils";

function JobRow({ job, onCancel }: { job: MindJob; onCancel: () => void }) {
  const [open, setOpen] = useState(job.status === "running");
  const detail = useResource(() => (open ? get<MindJob>(`/api/mind/jobs/${job.id}`) : Promise.resolve(null)),
    [open, job.id, job.status], ["mind.job"]);
  return (
    <li className="px-5 py-3">
      <div className="flex items-center gap-2">
        <button className="cursor-pointer text-sm font-medium hover:text-accent" onClick={() => setOpen(!open)}>#{job.id} {job.kind}</button>
        <StatusBadge status={job.status} />
        <span className="text-xs text-faint">{timeAgo(job.created_at)}</span>
        {job.status === "running" && <Button size="sm" variant="ghost" className="ml-auto" onClick={onCancel}><Square />Stop</Button>}
      </div>
      {open && detail.data && (
        <div className="mt-2 space-y-2">
          {!!Object.keys(detail.data.result ?? {}).length && <Json value={detail.data.result} />}
          <pre className="max-h-64 overflow-auto rounded-md border border-line bg-bg p-3 font-mono text-[11px] leading-relaxed whitespace-pre-wrap text-muted">{detail.data.log || "…"}</pre>
        </div>
      )}
    </li>
  );
}

export default function MindPage() {
  const status = useResource(() => get<MindStatus>("/api/mind/status"), [], ["mind.", "memory."]);
  const jobs = useResource(() => get<MindJob[]>("/api/mind/jobs"), [], ["mind.job"]);
  const apis = useResource(() => get<ApiKey[]>("/api/api-keys"), []);
  const convs = useResource(() => get<Conversation[]>("/api/conversations"), []);
  const [q, setQ] = useState("");
  const knowledge = useResource(() => get<MemoryRecord[]>(`/api/mind/knowledge${q ? `?q=${encodeURIComponent(q)}` : ""}`), [q], ["mind.", "memory."]);
  const choices = useModelChoices();

  const [sel, setSel] = useState<{ apis: number[]; convs: number[] }>({ apis: [], convs: [] });
  const [opts, setOpts] = useState({ include_memories: true, include_conversations: true });
  const [model, setModel] = useState("");
  const [ft, setFt] = useState({ base_model: "mlx-community/Qwen2.5-1.5B-Instruct-4bit", iters: 200, batch_size: 2, ollama_name: "", fuse: true });
  const [add, setAdd] = useState({ title: "", content: "" });
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const running = useMemo(() => jobs.data?.some((j) => j.status === "running"), [jobs.data]);

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setErr(null); setNote(null);
    try { await fn(); if (ok) setNote(ok); status.reload(); jobs.reload(); knowledge.reload(); apis.reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  const merge = () => run(async () => {
    const r = await post<{ results: { source: string; memories_added: number; examples_added: number }[] }>("/api/mind/merge",
      { api_key_ids: sel.apis, conversation_ids: sel.convs, ...opts });
    setNote(r.results.map((x) => `${x.source}: +${x.memories_added} memories, +${x.examples_added} examples`).join(" · "));
    setSel({ apis: [], convs: [] });
  });
  const s = status.data;

  return (
    <>
      <PageHeader title="Local Mind"
        description="One shared brain you build on purpose. Pick which APIs and chats to merge, then distill or train on them. Merging copies data, so each API stays isolated."
        actions={<Button variant="ghost" onClick={() => { if (confirm("Forget everything in the Local Mind? APIs keep their own data.")) run(() => post("/api/mind/reset"), "The Local Mind was reset."); }}><RotateCcw />Reset Mind</Button>} />
      <ErrorNote className="mb-4">{err ?? status.error}</ErrorNote>
      {note && <p className="mb-4 rounded-lg border border-ok/30 bg-ok/5 px-4 py-2 text-sm text-ok">{note}</p>}

      <div className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Stat label="Knowledge facts" value={s?.knowledge ?? "—"} icon={<Brain />} sub="Used by hub chats, tasks and the Local Mind agent" />
        <Stat label="Training examples" value={s?.examples ?? "—"} icon={<FlaskConical />} sub={s ? `${s.undistilled} not distilled yet` : undefined} />
        <Stat label="Merges" value={s?.merges.length ?? "—"} icon={<GitMerge />} sub={s?.merges[0] ? `last: ${s.merges[0].source}` : "none yet"} />
        <Stat label="Fine-tuning engine" value={s?.mlx_available ? "mlx-lm ready" : "not installed"} icon={<Network />}
          sub={s?.mlx_available ? s.python : "optional; see Train"} />
      </div>

      <div className="grid gap-6 xl:grid-cols-2">
        <Card>
          <CardHeader title="1 · Merge into the Mind" description="Choose sources. Their memories become Mind knowledge and their conversations become training examples. Re-merging adds only what's new." />
          <CardBody className="space-y-4">
            <div>
              <div className="mb-2 text-xs font-medium text-muted">APIs</div>
              <div className="max-h-48 space-y-1.5 overflow-y-auto rounded-lg border border-line p-3">
                {apis.data?.length ? apis.data.map((k) => (
                  <Checkbox key={k.id} checked={sel.apis.includes(k.id)} onChange={(v) => setSel({ ...sel, apis: v ? [...sel.apis, k.id] : sel.apis.filter((x) => x !== k.id) })}>
                    {k.name} <span className="text-xs text-faint">· {k.conversation_count} sessions · {k.memory_count} memories</span>
                  </Checkbox>
                )) : <p className="text-xs text-faint">No APIs yet. Create one on My APIs.</p>}
              </div>
            </div>
            <div>
              <div className="mb-2 text-xs font-medium text-muted">Hub chats</div>
              <div className="max-h-40 space-y-1.5 overflow-y-auto rounded-lg border border-line p-3">
                {convs.data?.length ? convs.data.map((c) => (
                  <Checkbox key={c.id} checked={sel.convs.includes(c.id)} onChange={(v) => setSel({ ...sel, convs: v ? [...sel.convs, c.id] : sel.convs.filter((x) => x !== c.id) })}>
                    {c.title} <span className="text-xs text-faint">· {c.message_count} messages</span>
                  </Checkbox>
                )) : <p className="text-xs text-faint">No chats yet.</p>}
              </div>
            </div>
            <div className="flex flex-wrap gap-4">
              <Checkbox checked={opts.include_memories} onChange={(v) => setOpts({ ...opts, include_memories: v })}>API memories</Checkbox>
              <Checkbox checked={opts.include_conversations} onChange={(v) => setOpts({ ...opts, include_conversations: v })}>Conversations</Checkbox>
            </div>
            <Button onClick={merge} disabled={!sel.apis.length && !sel.convs.length}><GitMerge />Merge {sel.apis.length + sel.convs.length || ""} source{sel.apis.length + sel.convs.length === 1 ? "" : "s"}</Button>
            {!!s?.merges.length && (
              <ul className="space-y-1 border-t border-line pt-3 text-xs text-muted">
                {s.merges.slice(0, 6).map((m) => <li key={m.id}>{formatTime(m.created_at)} · {m.source}: +{m.memories_added} memories, +{m.examples_added} examples</li>)}
              </ul>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="2 · Train the Mind" description="Everything runs on this computer." />
          <CardBody className="space-y-5">
            <div className="space-y-2">
              <div className="text-sm font-medium">Distill knowledge</div>
              <p className="text-xs text-muted">A local model reads the merged conversations and writes short, durable facts into the Mind. Works with any model, right now.</p>
              <div className="flex gap-2">
                <Select value={model} onChange={(e) => setModel(e.target.value)} className="flex-1">
                  <option value="">Default model</option>
                  <ModelOptions models={choices.models.filter((m) => !m.is_cloud)} routes={choices.routes} />
                </Select>
                <Button disabled={running || !s?.undistilled} onClick={() => {
                  const c = splitChoice(model);
                  run(() => post("/api/mind/jobs/distill", { provider_id: c.provider_id, model: c.model_name }), "Distilling…");
                }}><Wand2 />Distill {s?.undistilled ? `(${s.undistilled})` : ""}</Button>
              </div>
            </div>
            <div className="space-y-2 border-t border-line pt-4">
              <div className="text-sm font-medium">Export training data</div>
              <p className="text-xs text-muted">Writes chat-format <code className="font-mono">train.jsonl</code> / <code className="font-mono">valid.jsonl</code> files you can use with any fine-tuning tool.</p>
              <Button variant="secondary" disabled={running || (s?.examples ?? 0) + (s?.knowledge ?? 0) < 2} onClick={() => run(() => post("/api/mind/jobs/export", {}), "Exporting…")}><Download />Export dataset</Button>
            </div>
            <div className="space-y-3 border-t border-line pt-4">
              <div className="text-sm font-medium">Fine-tune a model (LoRA)</div>
              {!s?.mlx_available && (
                <div className="rounded-lg border border-warn/30 bg-warn/5 p-3 text-xs text-muted">
                  Needs Apple&apos;s <b>mlx-lm</b> (Apple Silicon). Install it once in a terminal:
                  <code className="mt-1 block font-mono text-fg">{s?.python ?? "python3"} -m pip install mlx-lm</code>
                  <button className="mt-1 cursor-pointer text-accent underline" onClick={() => run(() => get("/api/mind/status?recheck=true"))}>Check again</button>
                </div>
              )}
              <Field label="Base model" hint="A Hugging Face model id (MLX format is fastest), or a local folder.">
                <Input value={ft.base_model} onChange={(e) => setFt({ ...ft, base_model: e.target.value })} className="font-mono text-xs" />
              </Field>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label="Iterations"><Input type="number" min={1} value={ft.iters} onChange={(e) => setFt({ ...ft, iters: Number(e.target.value) })} /></Field>
                <Field label="Batch size"><Input type="number" min={1} max={64} value={ft.batch_size} onChange={(e) => setFt({ ...ft, batch_size: Number(e.target.value) })} /></Field>
                <Field label="Ollama name (optional)"><Input value={ft.ollama_name} placeholder="my-mind" onChange={(e) => setFt({ ...ft, ollama_name: e.target.value.toLowerCase() })} /></Field>
              </div>
              <Checkbox checked={ft.fuse} onChange={(v) => setFt({ ...ft, fuse: v })}>Fuse the adapter into a standalone model (needed to import into Ollama)</Checkbox>
              <Button disabled={running || !s?.mlx_available || !ft.base_model} onClick={() => run(() => post("/api/mind/jobs/finetune",
                { ...ft, ollama_name: ft.ollama_name || null }), "Fine-tuning started. Downloading the base model can take a while.")}><FlaskConical />Start fine-tuning</Button>
            </div>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Jobs" />
          {!jobs.data?.length ? <Empty icon={<FlaskConical />} title="No jobs yet" /> : (
            <ul className="divide-y divide-line">
              {jobs.data.map((j) => <JobRow key={j.id} job={j} onCancel={() => run(() => post(`/api/mind/jobs/${j.id}/cancel`))} />)}
            </ul>
          )}
        </Card>

        <Card>
          <CardHeader title="What the Mind knows" actions={<Input placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} className="w-48" />} />
          <ul className="max-h-[28rem] divide-y divide-line overflow-y-auto">
            {knowledge.data?.map((r) => (
              <li key={r.id} className="flex items-start gap-2 px-5 py-2.5 text-sm">
                <div className="min-w-0 flex-1">
                  {r.title && <div className="font-medium">{r.title}</div>}
                  <div className="text-muted">{r.content}</div>
                  <div className="mt-1 flex flex-wrap gap-1">{r.tags.map((t) => <Badge key={t}>{t}</Badge>)}</div>
                </div>
                <Button size="icon" variant="ghost" title="Forget" onClick={() => run(() => del(`/api/memory/${r.id}`))}><Trash2 /></Button>
              </li>
            ))}
            {!knowledge.data?.length && <li className="px-5 py-4 text-sm text-faint">Empty. Merge an API, or add a fact below.</li>}
          </ul>
          <CardBody className="space-y-2 border-t border-line">
            <Input placeholder="Title" value={add.title} onChange={(e) => setAdd({ ...add, title: e.target.value })} />
            <Textarea rows={2} placeholder="A fact the Mind should know" value={add.content} onChange={(e) => setAdd({ ...add, content: e.target.value })} />
            <Button size="sm" disabled={!add.content.trim()} onClick={() => run(async () => { await post("/api/mind/knowledge", add); setAdd({ title: "", content: "" }); })}><Plus />Add fact</Button>
          </CardBody>
        </Card>
      </div>
    </>
  );
}
