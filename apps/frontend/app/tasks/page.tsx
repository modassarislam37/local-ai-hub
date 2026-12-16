"use client";
import { Ban, ChevronDown, ChevronRight, ListChecks, Play, RotateCcw, ShieldCheck, ShieldX } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { ApprovalCard, usePendingApprovals } from "@/components/approvals";
import { Badge, StatusBadge, toneFor } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Select, Textarea } from "@/components/ui/form";
import { Empty, ErrorNote, Json, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, post, type Agent, type Model, type ModelRoute, type Step, type Task } from "@/lib/api";
import { ModelOptions, useModelChoices } from "@/components/model-options";
import { cn, formatTime, timeAgo } from "@/lib/utils";

const ACTIVE = ["pending", "planning", "running", "awaiting_approval", "verifying"];

function NewTask({ agents, models, routes, presetAgent, onCreated }: {
  agents: Agent[]; models: Model[]; routes: ModelRoute[]; presetAgent: string | null; onCreated: (t: Task) => void;
}) {
  const [objective, setObjective] = useState("");
  const [agentId, setAgentId] = useState(presetAgent ?? "");
  const [model, setModel] = useState("");
  const [mode, setMode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (presetAgent) setAgentId(presetAgent); }, [presetAgent]);
  const submit = async () => {
    setBusy(true); setErr(null);
    try {
      const [pid, ...name] = model.split("::");
      const t = await post<Task>("/api/tasks", {
        objective, agent_id: agentId ? Number(agentId) : null, autonomy_mode: mode || null,
        provider_id: pid ? Number(pid) : null, model_name: name.join("::") || null,
      });
      setObjective(""); onCreated(t);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  return (
    <Card>
      <CardHeader title="New task" description="The agent plans, requests approval for governed actions, executes, and is independently verified." />
      <CardBody className="space-y-3">
        <Textarea rows={3} value={objective} onChange={(e) => setObjective(e.target.value)}
          placeholder="e.g. Find all PDF files in my approved research folder, read them and summarise each in two sentences." />
        <div className="space-y-2.5">
          <Field label="Agent">
            <Select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
              <option value="">Auto-select</option>
              {agents.filter((a) => a.enabled).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </Select>
          </Field>
          <Field label="Model">
            <Select value={model} onChange={(e) => setModel(e.target.value)}>
              <option value="">Agent / default</option>
              <ModelOptions models={models} routes={routes} />
            </Select>
          </Field>
          <Field label="Autonomy">
            <Select value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="">Agent / global</option>
              <option value="supervised">Supervised</option>
              <option value="controlled">Controlled</option>
              <option value="restricted">Restricted</option>
            </Select>
          </Field>
        </div>
        <ErrorNote>{err}</ErrorNote>
        <Button onClick={submit} disabled={busy || objective.trim().length < 3} className="w-full"><Play />Start task</Button>
      </CardBody>
    </Card>
  );
}

function StepRow({ s }: { s: Step }) {
  const [open, setOpen] = useState(s.status === "awaiting_approval" || s.kind === "verify");
  const hasBody = s.thought || Object.keys(s.tool_args ?? {}).length || Object.keys(s.result ?? {}).length || s.error || Object.keys(s.verification ?? {}).length;
  const title = s.kind === "tool" ? s.tool_name : s.kind === "plan" ? "Plan" : s.kind === "finish" ? "Agent finished" : s.kind === "verify" ? "Independent verification" : s.description;
  return (
    <li className="relative pl-7">
      <span className={cn("absolute top-2.5 left-1.5 size-2.5 rounded-full ring-4 ring-panel",
        { ok: "bg-ok", bad: "bg-bad", warn: "bg-warn", info: "bg-info", neutral: "bg-faint", accent: "bg-accent" }[toneFor(s.status)])} />
      <button className="flex w-full cursor-pointer items-center gap-2 py-1.5 text-left" onClick={() => setOpen(!open)} disabled={!hasBody}>
        {hasBody ? (open ? <ChevronDown className="size-3.5 text-faint" /> : <ChevronRight className="size-3.5 text-faint" />) : <span className="w-3.5" />}
        <span className="text-xs text-faint">{s.index}</span>
        <span className={cn("text-sm", s.kind === "tool" && "font-mono")}>{title}</span>
        <StatusBadge status={s.status} />
        {s.verification?.passed === true && s.kind === "tool" && <Badge tone="ok"><ShieldCheck className="size-3" />verified</Badge>}
        {s.verification?.passed === false && s.kind === "tool" && <Badge tone="bad"><ShieldX className="size-3" />unverified</Badge>}
        <span className="ml-auto text-[11px] text-faint">{timeAgo(s.finished_at ?? s.started_at)}</span>
      </button>
      {open && hasBody && (
        <div className="mb-3 ml-5 space-y-2 text-xs">
          {s.thought && <p className="text-muted italic">“{s.thought}”</p>}
          {s.kind === "tool" && <div><div className="mb-1 text-faint">Arguments</div><Json value={s.tool_args} /></div>}
          {s.error && <ErrorNote>{s.error}</ErrorNote>}
          {s.kind === "plan" && Array.isArray(s.result?.plan) && (
            <ol className="list-decimal space-y-0.5 pl-5 text-muted">{(s.result.plan as string[]).map((p, i) => <li key={i}>{p}</li>)}</ol>
          )}
          {s.kind === "tool" && Object.keys(s.result ?? {}).length > 0 && <div><div className="mb-1 text-faint">Result</div><Json value={s.result} /></div>}
          {s.kind === "tool" && Array.isArray(s.verification?.checks) && (
            <ul className="text-muted">{(s.verification.checks as string[]).map((c, i) => <li key={i}>• {c}</li>)}</ul>
          )}
        </div>
      )}
    </li>
  );
}

function TaskDetail({ id, agents }: { id: number; agents: Agent[] }) {
  const task = useResource(() => get<Task>(`/api/tasks/${id}`), [id], ["task.", "step.", "approval."]);
  const approvals = usePendingApprovals();
  const [err, setErr] = useState<string | null>(null);
  const t = task.data;
  if (task.error) return <ErrorNote>{task.error}</ErrorNote>;
  if (!t) return null;
  const act = async (what: "cancel" | "resume") => {
    setErr(null);
    try { await post(`/api/tasks/${t.id}/${what}`); task.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const mine = approvals.data?.filter((a) => a.task_id === t.id) ?? [];
  const agent = agents.find((a) => a.id === t.agent_id);
  return (
    <div className="space-y-4">
      <Card>
        <div className="flex items-start gap-4 p-5">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 text-xs text-faint">Task #{t.id} <StatusBadge status={t.status} />{t.attempt > 1 && <Badge>attempt {t.attempt}</Badge>}</div>
            <h2 className="mt-1.5 text-base font-medium leading-snug">{t.objective}</h2>
            <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
              <span>Agent: {agent?.name ?? "—"}</span>
              <span>Model: <span className="font-mono">{t.model_name ?? "pending"}</span></span>
              <span>Autonomy: <Badge tone={toneFor(t.autonomy_mode)}>{t.autonomy_mode}</Badge></span>
              <span>Started {formatTime(t.started_at)}</span>
            </div>
          </div>
          <div className="flex shrink-0 gap-2">
            {ACTIVE.includes(t.status) && <Button variant="danger" size="sm" onClick={() => act("cancel")}><Ban />Stop</Button>}
            {t.status === "interrupted" && t.resumable && <Button size="sm" onClick={() => act("resume")}><RotateCcw />Resume</Button>}
            <Link href={`/logs?task_id=${t.id}`}><Button variant="ghost" size="sm">Logs</Button></Link>
          </div>
        </div>
        {(t.error || err) && <div className="px-5 pb-4"><ErrorNote>{err ?? t.error}</ErrorNote>{t.status === "interrupted" && !t.resumable && <p className="mt-2 text-xs text-muted">This task is not safely resumable because an action with side effects may have partially run. Review the steps and start a new task.</p>}</div>}
      </Card>

      {mine.length > 0 && (
        <div className="space-y-2">{mine.map((a) => <ApprovalCard key={a.id} a={a} onDone={() => { approvals.reload(); task.reload(); }} />)}</div>
      )}

      <Card>
        <CardHeader title="Execution" description={`${t.steps?.filter((s) => s.kind === "tool").length ?? 0} of ${t.max_steps} tool calls used`} />
        <CardBody>
          {t.steps?.length ? (
            <ol className="relative space-y-0.5 before:absolute before:top-3 before:bottom-3 before:left-[11px] before:w-px before:bg-line">
              {t.steps.map((s) => <StepRow key={s.id} s={s} />)}
            </ol>
          ) : <p className="text-sm text-faint">{ACTIVE.includes(t.status) ? "Planning…" : "No steps recorded."}</p>}
        </CardBody>
      </Card>

      {t.verification?.checks && (
        <Card>
          <CardHeader title="Verification" description="Checked by Local AI Hub, independently of what the model claims."
            actions={<Badge tone={t.verification.passed ? "ok" : "bad"}>{t.verification.passed ? "passed" : "failed"}</Badge>} />
          <CardBody className="space-y-1.5 text-sm">
            {t.verification.checks.map((c) => (
              <div key={c.name} className="flex items-start gap-2">
                {c.passed ? <ShieldCheck className="mt-0.5 size-4 text-ok" /> : <ShieldX className="mt-0.5 size-4 text-bad" />}
                <div><span>{c.name}</span> <span className="text-muted">— {c.detail}</span></div>
              </div>
            ))}
            {t.verification.warnings?.map((w, i) => <p key={i} className="text-xs text-warn">⚠ {w}</p>)}
          </CardBody>
        </Card>
      )}

      {t.report && (
        <Card>
          <CardHeader title="Final report" />
          <CardBody><div className="text-sm leading-relaxed whitespace-pre-wrap">{t.report}</div></CardBody>
        </Card>
      )}
    </div>
  );
}

function TasksInner() {
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("id") ? Number(params.get("id")) : null;
  const tasks = useResource(() => get<Task[]>("/api/tasks"), [], ["task."]);
  const agents = useResource(() => get<Agent[]>("/api/agents"), []);
  const choices = useModelChoices();
  const select = (id: number) => router.push(`/tasks?id=${id}`);

  return (
    <>
      <PageHeader title="Tasks" description="Objectives executed by agents under governance, with full step history." />
      <div className="grid gap-6 xl:grid-cols-[400px_1fr]">
        <div className="space-y-4">
          <NewTask agents={agents.data ?? []} models={choices.models} routes={choices.routes} presetAgent={params.get("agent")} onCreated={(t) => { tasks.reload(); select(t.id); }} />
          <Card>
            <CardHeader title="History" />
            {tasks.data?.length === 0 ? <Empty icon={<ListChecks />} title="No tasks yet" /> : (
              <ul className="max-h-[60vh] divide-y divide-line overflow-y-auto">
                {tasks.data?.map((t) => (
                  <li key={t.id}>
                    <button onClick={() => select(t.id)} className={cn("w-full cursor-pointer px-5 py-3 text-left hover:bg-panel-2/50", t.id === selected && "bg-panel-2")}>
                      <div className="flex items-center gap-2"><span className="text-xs text-faint">#{t.id}</span><StatusBadge status={t.status} /><span className="ml-auto text-[11px] text-faint">{timeAgo(t.created_at)}</span></div>
                      <div className="mt-1 line-clamp-2 text-sm">{t.objective}</div>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
        <div className="min-w-0">
          {selected ? <TaskDetail id={selected} agents={agents.data ?? []} /> : (
            <Card><Empty icon={<ListChecks />} title="Select a task">Pick a task from the history or start a new one.</Empty></Card>
          )}
        </div>
      </div>
    </>
  );
}

export default function TasksPage() {
  return <Suspense><TasksInner /></Suspense>;
}
