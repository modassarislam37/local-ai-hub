"use client";
import { ArrowDownToLine, ArrowUpToLine, Play, Rocket, ThumbsDown, ThumbsUp } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Select, Switch } from "@/components/ui/form";
import { ErrorNote, PageHeader, Table } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, patch, post } from "@/lib/api";
import { timeAgo } from "@/lib/utils";

type Analysis = {
  task_class: string; goal: string; up: number; down: number; ratings: number; weakness: number; state: string;
  models: Record<string, { up: number; down: number }>; program_id: number | null;
};
type Assignment = {
  id: number; task_class: string; model: string; program_id: number | null; status: string; share: number;
  verdict: { decision?: string; why?: string; trial_up?: number; trial_down?: number; others_bad?: number; trial_bad?: number };
  started_at: string; decided_at: string | null;
};
type Receipt = { id: number; ts: string; event_type: string; status: string; payload: Record<string, unknown> };
type Overview = {
  settings: Record<string, string | number | boolean>; trainee: string | null; local_models: string[];
  feedback: { up: number; down: number }; analysis: Analysis[]; assignments: Assignment[];
  programs: { id: number; name: string; status: string; current_model: string | null; best_score: number | null }[];
  activity: Receipt[];
};

const STATE_TONE: Record<string, Tone> = { weak: "bad", good: "ok", "needs ratings": "neutral", training: "info", "on trial": "accent" };
const STATUS_TONE: Record<string, Tone> = { canary: "accent", promoted: "ok", rolled_back: "bad", replaced: "neutral" };

function describe(r: Receipt): string {
  const p = r.payload;
  if (r.event_type === "autopilot.cycle") {
    return p.action === "training"
      ? `Started training ${p.trainee} for ${p.task_class} (${p.focus_prompts} 👎 questions, ${p.liked_lessons_added} 👍 answers as lessons)`
      : `Checked: ${p.reason}`;
  }
  if (p.trial_started) return `Trial started: ${p.trial_started} for ${p.task_class}`;
  if (p.decision) return `${p.decision === "promote" ? "Promoted" : "Rolled back"} ${p.trial} for ${p.task_class}${p.manual ? " (by you)" : ""}`;
  return r.event_type;
}

export default function AutopilotPage() {
  const o = useResource(() => get<Overview>("/api/autopilot"), [], ["autopilot.", "training."]);
  const kbs = useResource(() => get<{ id: number; name: string }[]>("/api/knowledge"), []);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const s = o.data?.settings ?? {};

  const act = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); await o.reload(); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  const set = (key: string, value: unknown) => act(() => patch("/api/settings", { values: { [key]: value } }));
  const runNow = async () => {
    setBusy(true);
    await act(async () => {
      const r = await post<{ action: string; reason?: string; task_class?: string }>("/api/autopilot/run");
      if (r.action !== "training") setErr(`Nothing to train: ${r.reason}`);
    });
    setBusy(false);
  };

  return (
    <>
      <PageHeader title="Autopilot"
        description="The hub improves its own models from your 👍 / 👎: it finds the weakest kind of task, trains a model for it overnight, tries the new model on a share of requests, then keeps it or rolls it back."
        actions={<Button variant="secondary" disabled={busy} onClick={runNow}><Play />{busy ? "Checking…" : "Run now"}</Button>} />
      <ErrorNote className="mb-4">{err ?? o.error}</ErrorNote>

      <div className="grid gap-6 xl:grid-cols-[1fr_360px]">
        <div className="min-w-0 space-y-6">
          <Card>
            <CardHeader title="How each kind of task is going" description={`From your ratings in Chat over the last 30 days: ${o.data?.feedback.up ?? 0} 👍, ${o.data?.feedback.down ?? 0} 👎 in total.`} />
            <Table>
              <thead><tr><th>Task type</th><th>Ratings</th><th>👎 share</th><th>Status</th><th>By model</th></tr></thead>
              <tbody>
                {o.data?.analysis.map((a) => (
                  <tr key={a.task_class}>
                    <td><div className="font-medium capitalize">{a.task_class}</div><div className="max-w-64 text-xs text-faint">{a.goal}</div></td>
                    <td className="tabular-nums"><ThumbsUp className="mr-1 inline size-3 text-ok" />{a.up} <ThumbsDown className="mr-1 ml-2 inline size-3 text-bad" />{a.down}</td>
                    <td className="tabular-nums">{Math.round(a.weakness * 100)}%</td>
                    <td>
                      <Badge tone={STATE_TONE[a.state] ?? "neutral"}>{a.state}</Badge>
                      {a.program_id && <Link href="/training" className="ml-2 text-xs text-accent hover:underline">program</Link>}
                    </td>
                    <td className="text-xs text-muted">
                      {Object.entries(a.models).map(([m, c]) => <div key={m} className="font-mono">{m}: {c.up}👍 {c.down}👎</div>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <CardBody className="text-xs text-muted">
              A task type is <b>weak</b> when at least {String(s.autopilot_min_ratings ?? 5)} ratings are in and a quarter or more are 👎 (smoothed). Private questions are never used.
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="Trained models" description="On trial: answers this share of `auto` requests of its task type. Promoted: preferred for that task type." />
            {!o.data?.assignments.length ? (
              <CardBody className="text-sm text-muted">No trained models yet. Rate some chat answers, then let Autopilot run.</CardBody>
            ) : (
              <Table>
                <thead><tr><th>Model</th><th>Task type</th><th>Status</th><th>Ratings on trial</th><th>Why</th><th /></tr></thead>
                <tbody>
                  {o.data.assignments.map((a) => (
                    <tr key={a.id}>
                      <td className="font-mono text-xs">{a.model}</td>
                      <td className="capitalize">{a.task_class}</td>
                      <td><Badge tone={STATUS_TONE[a.status] ?? "neutral"}>{a.status === "canary" ? `trial · ${Math.round(a.share * 100)}%` : a.status.replace("_", " ")}</Badge>
                        <div className="mt-0.5 text-[11px] text-faint">{timeAgo(a.decided_at ?? a.started_at)}</div></td>
                      <td className="tabular-nums text-xs">{a.verdict.trial_up ?? 0}👍 {a.verdict.trial_down ?? 0}👎</td>
                      <td className="max-w-56 text-xs text-muted">{a.verdict.why ?? "waiting for ratings"}</td>
                      <td className="space-x-1 text-right whitespace-nowrap">
                        {a.status !== "promoted" && <Button size="sm" variant="ghost" onClick={() => act(() => post(`/api/autopilot/assignments/${a.id}`, { decision: "promote" }))}><ArrowUpToLine />Promote</Button>}
                        {(a.status === "canary" || a.status === "promoted") && <Button size="sm" variant="ghost" onClick={() => act(() => post(`/api/autopilot/assignments/${a.id}`, { decision: "rollback" }))}><ArrowDownToLine />Roll back</Button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
            <CardBody className="text-xs text-muted">Trials and promotions affect chats that use the <b>auto</b> model. Pick “auto” in Chat to benefit.</CardBody>
          </Card>

          <Card>
            <CardHeader title="Activity" description="Every Autopilot step is a receipt in the ledger." />
            {!o.data?.activity.length ? <CardBody className="text-sm text-muted">Nothing yet.</CardBody> : (
              <ul className="divide-y divide-line">
                {o.data.activity.map((r) => (
                  <li key={r.id} className="flex items-start gap-3 px-5 py-2 text-sm">
                    <span className="w-20 shrink-0 text-xs text-faint">{timeAgo(r.ts)}</span>
                    <span className={r.status === "failed" ? "text-bad" : ""}>{describe(r)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        <div className="space-y-6">
          <Card>
            <CardHeader title="Settings" />
            <CardBody className="space-y-4">
              <label className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2.5 text-sm">
                <span className="flex items-center gap-2"><Rocket className="size-4 text-accent" />Autopilot<span className="block text-xs text-muted">{s.autopilot_enabled ? "On" : "Off: nothing runs by itself"}</span></span>
                <Switch checked={s.autopilot_enabled === true} onChange={(v) => set("autopilot_enabled", v)} />
              </label>
              <Field label="Daily run at (hour, 0-23)" hint={s.autopilot_last_cycle ? `Last run: ${s.autopilot_last_cycle}` : "Not run yet"}>
                <Input type="number" min={0} max={23} value={String(s.autopilot_hour ?? 3)} onChange={(e) => set("autopilot_hour", Number(e.target.value))} />
              </Field>
              <Field label="Model to improve" hint={o.data?.trainee ? `Now: ${o.data.trainee}` : "Needs a Qwen3 or Llama 3 model (ollama pull qwen3:8b)"}>
                <Select value={String(s.autopilot_trainee ?? "")} onChange={(e) => set("autopilot_trainee", e.target.value)}>
                  <option value="">Automatic (most-rated model that can be fine-tuned)</option>
                  {o.data?.local_models.map((m) => <option key={m} value={m}>{m}</option>)}
                </Select>
              </Field>
              <Field label="Judge" hint="Local models only: your chats are the material.">
                <Select value={String(s.autopilot_judge ?? "")} onChange={(e) => set("autopilot_judge", e.target.value)}>
                  <option value="">Automatic (another local model)</option>
                  {o.data?.local_models.map((m) => <option key={m} value={m}>{m}</option>)}
                </Select>
              </Field>
              <Field label="Learn from documents">
                <Select value={String(s.autopilot_knowledge_base_id ?? 0)} onChange={(e) => set("autopilot_knowledge_base_id", Number(e.target.value))}>
                  <option value="0">None</option>
                  {kbs.data?.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
                </Select>
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Trial share (%)">
                  <Input type="number" min={5} max={100} step={5} value={Math.round(Number(s.autopilot_canary_share ?? 0.2) * 100)}
                    onChange={(e) => set("autopilot_canary_share", Number(e.target.value) / 100)} />
                </Field>
                <Field label="Ratings needed">
                  <Input type="number" min={1} value={String(s.autopilot_min_ratings ?? 5)} onChange={(e) => set("autopilot_min_ratings", Number(e.target.value))} />
                </Field>
              </div>
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="How it works" />
            <CardBody className="space-y-2 text-sm text-muted">
              <p><b>1.</b> You rate answers in Chat with 👍 / 👎.</p>
              <p><b>2.</b> Daily, it picks the task type with the most 👎 and trains your model for it in the Training Center. Your 👎 questions guide the lessons, and your 👍 answers become lessons as they are.</p>
              <p><b>3.</b> A new model is only kept if it beats the old one on the exam. Then it goes on trial.</p>
              <p><b>4.</b> After enough ratings it is promoted, or rolled back if it is rated worse. You can override both.</p>
            </CardBody>
          </Card>
        </div>
      </div>
    </>
  );
}
