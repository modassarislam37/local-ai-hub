"use client";
import { Check, GraduationCap, Play, Plus, Square, Trash2, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Switch, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader, Table } from "@/components/ui/misc";
import { useModelChoices } from "@/components/model-options";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, qs, type Agent } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";

type MemberRef = { type: "model" | "agent" | "auto"; model?: string; provider_id?: number; agent_id?: number };
type Scores = Record<string, number>;
type Round = {
  id: number; round: number; status: string; phase: string; focus: string[]; stats: Record<string, number | string | boolean>;
  scores_before: Scores; scores_after: Scores; avg_before: number | null; avg_after: number | null;
  model_trained: string | null; error: string; created_at: string; finished_at: string | null; log?: string;
};
type Program = {
  id: number; name: string; goal: string; skills: string[]; trainee_model: string; base_model: string;
  output_name: string; method: "lora" | "dataset"; teachers: MemberRef[]; judge: MemberRef | null;
  config: Record<string, number | boolean | string>; status: string; best_score: number | null;
  current_model: string | null; lessons: { accepted: number; rejected: number; pending: number };
  exam_questions: number; rounds: Round[]; updated_at: string;
};
type Lesson = {
  id: number; skill: string; prompt: string; response: string; teacher: string; score: number | null;
  verdict: string; judge_note: string;
};

const STATUS_TONE: Record<string, Tone> = { idle: "neutral", training: "info", graduated: "ok", failed: "bad" };
const PHASES = ["curriculum", "exam", "baseline", "lessons", "review", "dataset", "training", "final_exam", "done"];

function refLabel(r: MemberRef | null, agents: Agent[]): string {
  if (!r || r.type === "auto") return "auto (smart router)";
  if (r.type === "agent") return `agent: ${agents.find((a) => a.id === r.agent_id)?.name ?? `#${r.agent_id}`}`;
  return r.model ?? "?";
}

function ScoreBar({ value, target }: { value: number | undefined; target: number }) {
  const v = value ?? 0;
  return (
    <div className="relative h-2 w-full overflow-hidden rounded bg-panel-2">
      <div className={cn("h-full", v >= target ? "bg-ok" : v >= target - 2 ? "bg-warn" : "bg-bad")} style={{ width: `${v * 10}%` }} />
      <div className="absolute top-0 h-full w-px bg-fg/60" style={{ left: `${target * 10}%` }} />
    </div>
  );
}

export default function TrainingPage() {
  const programs = useResource(() => get<Program[]>("/api/training/programs"), [], ["training."]);
  const agents = useResource(() => get<Agent[]>("/api/agents"), []);
  const [selected, setSelected] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (selected === null && programs.data?.length) setSelected(programs.data[0].id);
  }, [programs.data, selected]);
  const program = programs.data?.find((p) => p.id === selected) ?? null;

  const act = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); await programs.reload(); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };

  return (
    <>
      <PageHeader title="AI Training Center"
        description="Connected models and agents teach a trainee model: they write lessons, a judge grades them, the trainee is fine-tuned and examined, round after round."
        actions={<Button onClick={() => setCreating(true)}><Plus />New trainee</Button>} />
      <ErrorNote className="mb-4">{err ?? programs.error}</ErrorNote>
      {!programs.data?.length ? (
        <Card><Empty icon={<GraduationCap />} title="No AI in training yet">
          Pick a model to train, give it a goal, choose its teachers, and start a round.</Empty></Card>
      ) : (
        <div className="grid gap-6 xl:grid-cols-[300px_1fr]">
          <div className="space-y-2">
            {programs.data.map((p) => (
              <button key={p.id} onClick={() => setSelected(p.id)}
                className={cn("w-full cursor-pointer rounded-xl border p-3 text-left transition-colors",
                  p.id === selected ? "border-accent bg-accent/10" : "border-line bg-panel hover:border-line-strong")}>
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">{p.name}</span>
                  <Badge tone={STATUS_TONE[p.status] ?? "neutral"}>{p.status}</Badge>
                </div>
                <div className="mt-1 truncate text-xs text-muted">{p.current_model ?? p.trainee_model}</div>
                <div className="mt-2 text-xs text-faint">
                  {p.rounds.length} round{p.rounds.length === 1 ? "" : "s"} · best {p.best_score ?? "–"}/10 · {p.lessons.accepted} lessons
                </div>
              </button>
            ))}
          </div>
          {program && <ProgramDetail program={program} agents={agents.data ?? []} act={act}
            onDeleted={() => { setSelected(null); programs.reload(); }} />}
        </div>
      )}
      <CreateDialog open={creating} onClose={() => setCreating(false)} agents={agents.data ?? []}
        onCreated={(id) => { setCreating(false); programs.reload(); setSelected(id); }} />
    </>
  );
}

function ProgramDetail({ program: p, agents, act, onDeleted }: {
  program: Program; agents: Agent[]; act: (fn: () => Promise<unknown>) => Promise<void>; onDeleted: () => void;
}) {
  const running = p.rounds.find((r) => r.status === "running");
  const latest = running ?? p.rounds[p.rounds.length - 1];
  const [logRound, setLogRound] = useState<number | null>(null);
  const roundId = logRound ?? latest?.id ?? null;
  const detail = useResource(() => (roundId ? get<Round>(`/api/training/runs/${roundId}`) : Promise.resolve(null)), [roundId], ["training."]);
  const [verdict, setVerdict] = useState("");
  const lessons = useResource(() => get<Lesson[]>(`/api/training/programs/${p.id}/examples${qs({ verdict, limit: 50 })}`),
    [p.id, verdict], ["training."]);
  const target = Number(p.config.target_score ?? 8);
  const scores = latest ? (Object.keys(latest.scores_after).length ? latest.scores_after : latest.scores_before) : {};

  return (
    <div className="min-w-0 space-y-6">
      <Card>
        <CardHeader title={p.name} description={p.goal || "No goal written"}
          actions={<>
            {running
              ? <Button variant="danger" onClick={() => act(() => post(`/api/training/runs/${running.id}/stop`))}><Square />Stop</Button>
              : <Button onClick={() => act(() => post(`/api/training/programs/${p.id}/start`))}><Play />Start round {p.rounds.length + 1}</Button>}
            <Button variant="ghost" size="icon" aria-label="Delete program" disabled={!!running}
              onClick={() => confirm(`Delete '${p.name}' and its lessons? Trained models stay in Ollama.`) &&
                act(() => del(`/api/training/programs/${p.id}`)).then(onDeleted)}><Trash2 /></Button>
          </>} />
        <CardBody className="grid gap-4 text-sm md:grid-cols-3">
          <div><div className="text-xs text-faint">Trainee</div><div className="font-medium">{p.current_model ?? p.trainee_model}</div>
            <div className="text-xs text-muted">{p.method === "lora" ? `LoRA on ${p.base_model || "(set base weights)"}` : "dataset only (train elsewhere)"}</div></div>
          <div><div className="text-xs text-faint">Teachers</div>
            {(p.teachers.length ? p.teachers : [{ type: "auto" } as MemberRef]).map((t, i) => <div key={i}>{refLabel(t, agents)}</div>)}</div>
          <div><div className="text-xs text-faint">Judge</div><div>{refLabel(p.judge, agents)}</div>
            <div className="text-xs text-muted">keeps lessons ≥ {String(p.config.min_score)}/10 · graduates at {target}/10</div></div>
        </CardBody>
      </Card>

      {latest && (
        <Card>
          <CardHeader title={`Round ${latest.round}`} description={latest.status === "running" ? `Working: ${latest.phase}` :
            `${latest.status} ${latest.finished_at ? timeAgo(latest.finished_at) : ""}`} />
          <CardBody>
            <ol className="mb-5 flex flex-wrap gap-1.5">
              {PHASES.map((ph) => {
                const idx = PHASES.indexOf(latest.phase), mine = PHASES.indexOf(ph);
                const state = latest.status === "completed" || mine < idx ? "done" : mine === idx ? latest.status : "todo";
                return <li key={ph}><Badge tone={state === "done" ? "ok" : state === "running" ? "info" : state === "todo" ? "neutral" : "bad"}>{ph.replace("_", " ")}</Badge></li>;
              })}
            </ol>
            {latest.error && <ErrorNote className="mb-4">{latest.error}</ErrorNote>}
            {Object.keys(scores).length > 0 && (
              <div className="space-y-2.5">
                {p.skills.map((s) => (
                  <div key={s} className="grid grid-cols-[minmax(0,180px)_1fr_90px] items-center gap-3 text-sm">
                    <span className="truncate">{s}</span>
                    <ScoreBar value={scores[s]} target={target} />
                    <span className="text-right tabular-nums text-muted">
                      {latest.scores_before[s] ?? "–"}{Object.keys(latest.scores_after).length ? ` → ${latest.scores_after[s] ?? "–"}` : ""}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </CardBody>
        </Card>
      )}

      {p.rounds.length > 0 && (
        <Card>
          <CardHeader title="Rounds" />
          <Table>
            <thead><tr><th>#</th><th>Status</th><th>Exam</th><th>Lessons kept</th><th>Model</th><th /></tr></thead>
            <tbody>
              {[...p.rounds].reverse().map((r) => (
                <tr key={r.id}>
                  <td>{r.round}</td>
                  <td><Badge tone={r.status === "completed" ? "ok" : r.status === "running" ? "info" : r.status === "failed" ? "bad" : "neutral"}>{r.status === "running" ? r.phase : r.status}</Badge></td>
                  <td className="tabular-nums">{r.avg_before ?? "–"} → {r.avg_after ?? "–"}</td>
                  <td className="tabular-nums">{r.stats.accepted ?? "–"}{r.stats.rejected !== undefined ? ` (−${r.stats.rejected})` : ""}</td>
                  <td className="font-mono text-xs">{r.model_trained ?? "–"}{r.stats.promoted === false && <span className="ml-1.5 font-sans text-warn" title="Scored lower than the model it came from, so the program kept the previous one.">not kept</span>}</td>
                  <td className="text-right"><Button size="sm" variant={roundId === r.id ? "secondary" : "ghost"} onClick={() => setLogRound(r.id)}>Log</Button></td>
                </tr>
              ))}
            </tbody>
          </Table>
          {detail.data?.log && (
            <pre className="m-4 max-h-72 overflow-auto rounded-md border border-line bg-bg p-3 font-mono text-[11.5px] leading-relaxed text-muted">{detail.data.log}</pre>
          )}
        </Card>
      )}

      <Card>
        <CardHeader title="Lessons" description="Written by teachers, graded by the judge. You have the last word."
          actions={<>{(["", "accepted", "rejected", "pending"] as const).map((v) => (
            <Button key={v || "all"} size="sm" variant={verdict === v ? "default" : "ghost"} onClick={() => setVerdict(v)}>{v || "all"}</Button>
          ))}</>} />
        {!lessons.data?.length ? <Empty icon={<GraduationCap />} title="No lessons yet">Start a round and the teachers get to work.</Empty> : (
          <ul className="divide-y divide-line">
            {lessons.data.map((l) => (
              <li key={l.id} className="px-5 py-3 text-sm">
                <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
                  <Badge tone={l.verdict === "accepted" ? "ok" : l.verdict === "rejected" ? "bad" : "neutral"}>{l.verdict}{l.score !== null ? ` · ${l.score}` : ""}</Badge>
                  <Badge tone="accent">{l.skill}</Badge>
                  <span className="text-faint">by {l.teacher}</span>
                  {l.judge_note && <span className="text-muted">— {l.judge_note}</span>}
                  <span className="ml-auto flex gap-1">
                    <Button size="sm" variant="ghost" aria-label="Accept" disabled={l.verdict === "accepted"}
                      onClick={() => act(() => patch(`/api/training/examples/${l.id}`, { verdict: "accepted" })).then(lessons.reload)}><Check /></Button>
                    <Button size="sm" variant="ghost" aria-label="Reject" disabled={l.verdict === "rejected"}
                      onClick={() => act(() => patch(`/api/training/examples/${l.id}`, { verdict: "rejected" })).then(lessons.reload)}><X /></Button>
                  </span>
                </div>
                <div className="font-medium">{l.prompt}</div>
                <div className="mt-1 whitespace-pre-wrap text-muted">{l.response.length > 600 ? `${l.response.slice(0, 600)}…` : l.response}</div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

function CreateDialog({ open, onClose, agents, onCreated }: {
  open: boolean; onClose: () => void; agents: Agent[]; onCreated: (id: number) => void;
}) {
  const { models } = useModelChoices();
  const kbs = useResource(() => get<{ id: number; name: string; documents: number }[]>("/api/knowledge"), []);
  const presets = useResource(() => get<{ base_models: Record<string, string>; ollama_importable: Record<string, boolean> }>("/api/training/presets"), []);
  const chat = useMemo(() => models.filter((m) => !m.name.toLowerCase().includes("embed")), [models]);
  const [f, setF] = useState({
    name: "", goal: "", skills: "", trainee: "", base: "", output: "", method: "lora" as "lora" | "dataset",
    teachers: [] as string[], judge: "auto", kb: "", examples: 10, exam: 3, minScore: 7, target: 8, rounds: 3, auto: true, iters: 200,
  });
  const [err, setErr] = useState<string | null>(null);
  const set = (k: keyof typeof f, v: unknown) => setF((x) => ({ ...x, [k]: v }));
  const options = [
    ...chat.map((m) => ({ key: `m:${m.provider_id}:${m.name}`, label: `${m.name} · ${m.provider_name}`, cloud: m.is_cloud })),
    ...agents.filter((a) => a.enabled).map((a) => ({ key: `a:${a.id}`, label: `agent: ${a.name}`, cloud: false })),
  ];
  const toRef = (key: string): MemberRef => {
    if (key === "auto") return { type: "auto" };
    if (key.startsWith("a:")) return { type: "agent", agent_id: Number(key.slice(2)) };
    const [, pid, ...name] = key.split(":");
    return { type: "model", provider_id: Number(pid), model: name.join(":") };
  };
  const pickTrainee = (key: string) => {
    const name = key.split(":").slice(2).join(":");
    const base = presets.data?.base_models[name.replace(/:latest$/, "")] ?? "";
    setF((x) => ({ ...x, trainee: key, base: x.base || base, output: x.output || (x.name ? x.name.toLowerCase().replace(/[^a-z0-9._-]+/g, "-") : "") }));
  };
  const traineeName = f.trainee.split(":").slice(2).join(":").replace(/:latest$/, "");
  const cannotImport = f.method === "lora" && !!traineeName && presets.data?.ollama_importable[traineeName] === false;
  const submit = async () => {
    setErr(null);
    const [, pid, ...name] = f.trainee.split(":");
    try {
      const p = await post<{ id: number }>("/api/training/programs", {
        name: f.name, goal: f.goal, skills: f.skills.split(/[\n,]/).map((s) => s.trim()).filter(Boolean),
        trainee_model: name.join(":"), trainee_provider_id: Number(pid) || null, base_model: f.base || null,
        output_name: f.output || null, method: f.method, teachers: f.teachers.map(toRef),
        judge: f.judge === "auto" ? null : toRef(f.judge),
        config: { examples_per_skill: f.examples, exam_per_skill: f.exam, min_score: f.minScore, target_score: f.target,
          max_rounds: f.rounds, auto_continue: f.auto, iters: f.iters,
          ...(f.kb ? { knowledge_base_id: Number(f.kb) } : {}) },
      });
      onCreated(p.id);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };

  return (
    <Dialog open={open} onClose={onClose} title="New AI in training" wide>
      <div className="grid gap-4 md:grid-cols-2">
        <Field label="Name"><Input value={f.name} onChange={(e) => set("name", e.target.value)} placeholder="Support Bot" /></Field>
        <Field label="Trainee model" hint="The model to improve (it sits the exams).">
          <Select value={f.trainee} onChange={(e) => pickTrainee(e.target.value)}>
            <option value="">Choose…</option>
            {chat.filter((m) => !m.is_cloud).map((m) => <option key={m.id} value={`m:${m.provider_id}:${m.name}`}>{m.name}</option>)}
          </Select>
        </Field>
        <Field label="Goal" className="md:col-span-2"><Textarea rows={2} value={f.goal} onChange={(e) => set("goal", e.target.value)}
          placeholder="Answer customer questions about our product politely and correctly." /></Field>
        <Field label="Skills (one per line or comma separated)" hint="Leave empty and the lead teacher writes the curriculum." className="md:col-span-2">
          <Textarea rows={2} value={f.skills} onChange={(e) => set("skills", e.target.value)} placeholder="refund policy, troubleshooting, polite refusals" /></Field>
        <Field label="Learn from documents" hint="Teachers write lessons and exams from this knowledge base." className="md:col-span-2">
          <Select value={f.kb} onChange={(e) => set("kb", e.target.value)}>
            <option value="">None: teachers use their own knowledge</option>
            {kbs.data?.map((k) => <option key={k.id} value={k.id}>{k.name} ({k.documents} documents)</option>)}
          </Select>
        </Field>
        <Field label="Training method">
          <Select value={f.method} onChange={(e) => set("method", e.target.value)}>
            <option value="lora">LoRA fine-tune on this Mac (mlx-lm)</option>
            <option value="dataset">Dataset only (train elsewhere)</option>
          </Select>
        </Field>
        <Field label="Base weights to fine-tune" hint="Hugging Face id or folder; pre-filled for common models.">
          <Input value={f.base} onChange={(e) => set("base", e.target.value)} placeholder="mlx-community/Qwen3-8B-4bit" disabled={f.method !== "lora"} /></Field>
        {cannotImport && (
          <div className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-warn md:col-span-2">
            Ollama can&apos;t load fine-tuned {traineeName} models (Qwen2.5, Mistral and Gemma 2 aren&apos;t supported yet), so
            the round would stop. Pick a Qwen3 or Llama 3 trainee such as qwen3:8b, or use &quot;Dataset only&quot;.
          </div>
        )}
        <Field label="Name of trained versions in Ollama" hint="Saved as <name>:r1, :r2 …">
          <Input value={f.output} onChange={(e) => set("output", e.target.value)} placeholder="support-bot" /></Field>
        <Field label="Judge" hint="Grades lessons and exams. Best: a different, stronger model.">
          <Select value={f.judge} onChange={(e) => set("judge", e.target.value)}>
            <option value="auto">auto (smart router)</option>
            {options.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
          </Select>
        </Field>
        <div className="md:col-span-2">
          <div className="mb-1.5 text-xs font-medium text-muted">Teachers (models and agents that write lessons; none = auto)</div>
          <div className="grid max-h-40 gap-1.5 overflow-y-auto rounded-md border border-line p-2.5 sm:grid-cols-2">
            {options.map((o) => (
              <Checkbox key={o.key} checked={f.teachers.includes(o.key)}
                onChange={(v) => set("teachers", v ? [...f.teachers, o.key] : f.teachers.filter((x) => x !== o.key))}>
                <span className="truncate">{o.label}{o.cloud ? " ☁" : ""}</span>
              </Checkbox>
            ))}
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3 md:col-span-2">
          <Field label="Lessons / skill / round"><Input type="number" min={1} value={f.examples} onChange={(e) => set("examples", Number(e.target.value))} /></Field>
          <Field label="Exam questions / skill"><Input type="number" min={1} value={f.exam} onChange={(e) => set("exam", Number(e.target.value))} /></Field>
          <Field label="Judge bar (0-10)"><Input type="number" min={0} max={10} value={f.minScore} onChange={(e) => set("minScore", Number(e.target.value))} /></Field>
          <Field label="Graduate at (0-10)"><Input type="number" min={0} max={10} step={0.5} value={f.target} onChange={(e) => set("target", Number(e.target.value))} /></Field>
          <Field label="Max rounds"><Input type="number" min={1} value={f.rounds} onChange={(e) => set("rounds", Number(e.target.value))} /></Field>
          <Field label="Training iterations"><Input type="number" min={10} value={f.iters} onChange={(e) => set("iters", Number(e.target.value))} /></Field>
        </div>
        <label className="flex items-center justify-between gap-4 rounded-lg border border-line px-3 py-2.5 text-sm md:col-span-2">
          <span>Keep training automatically<span className="block text-xs text-muted">Start the next round, focused on weak skills, until it graduates or reaches max rounds.</span></span>
          <Switch checked={f.auto} onChange={(v) => set("auto", v)} />
        </label>
      </div>
      <ErrorNote className="mt-4">{err}</ErrorNote>
      <div className="mt-5 flex justify-end gap-2 border-t border-line pt-4">
        <Button variant="secondary" onClick={onClose}>Cancel</Button>
        <Button onClick={submit} disabled={!f.name.trim() || !f.trainee}><GraduationCap />Create</Button>
      </div>
    </Dialog>
  );
}
