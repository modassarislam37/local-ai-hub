"use client";
import { CheckCircle2, Download, ExternalLink, FlaskConical, LogIn, Loader2, Plug, Plus, Square, Trash2, Unplug } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { NewKeyBanner } from "@/components/api-key";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/form";
import { useResource } from "@/hooks/use-resource";
import { del, get, post, type ApiKey, type Model } from "@/lib/api";

export type AgentConn = {
  id: string; label: string; binary: string; account: string; install_hint: string; models: string[]; custom: boolean;
  installed: boolean; connected: boolean; mine: boolean; status: string | null; error: string | null;
  detail: string | null; apis: ApiKey[]; notice: string;
  can_install: boolean; can_login: boolean; login_help: string | null; job: SetupJob | null;
};
export type SetupJob = {
  id: string; agent: string; action: "install" | "login"; status: "running" | "succeeded" | "failed" | "cancelled";
  log: string; urls: string[]; codes: string[]; message: string;
};

/** Live view of an install or sign-in running for an agent. */
function JobView({ job, onFinished }: { job: SetupJob; onFinished: (j: SetupJob) => void }) {
  const [j, setJ] = useState(job);
  const [showLog, setShowLog] = useState(false);
  useEffect(() => {
    if (j.status !== "running") return;
    const t = setTimeout(async () => {
      try {
        const next = await get<SetupJob>(`/api/subscriptions/jobs/${j.id}`);
        setJ(next);
        if (next.status !== "running") onFinished(next);
      } catch { /* keep polling */ }
    }, 1200);
    return () => clearTimeout(t);
  }, [j, onFinished]);
  const running = j.status === "running";
  return (
    <div className={`mt-2 space-y-2 rounded-md border p-2.5 text-xs ${j.status === "failed" ? "border-bad/30 bg-bad/5" : "border-accent/30 bg-accent/5"}`}>
      <div className="flex items-center gap-2">
        {running ? <Loader2 className="size-3.5 animate-spin text-accent" /> : j.status === "succeeded" ? <CheckCircle2 className="size-3.5 text-ok" /> : null}
        <span className="font-medium">{j.action === "install" ? "Installing" : "Signing in"}{running ? "…" : `: ${j.status}`}</span>
        {running && <button className="ml-auto flex cursor-pointer items-center gap-1 text-faint hover:text-fg" onClick={() => post(`/api/subscriptions/jobs/${j.id}/cancel`, {})}><Square className="size-3" />Stop</button>}
      </div>
      {running && j.action === "login" && (
        <p className="text-muted">A sign-in page should open in your browser. Sign in there and allow access; this updates by itself.</p>
      )}
      {j.urls.slice(0, 1).map((u) => (
        <a key={u} href={u} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-accent hover:underline"><ExternalLink className="size-3" />Didn&apos;t open? Open the sign-in page</a>
      ))}
      {!!j.codes.length && <p>Code to enter on that page: <code className="rounded bg-bg px-1.5 py-0.5 font-mono text-sm">{j.codes[0]}</code></p>}
      {j.message && !running && <p className={j.status === "failed" ? "text-bad" : "text-muted"}>{j.message}</p>}
      <button className="cursor-pointer text-faint hover:text-fg" onClick={() => setShowLog(!showLog)}>{showLog ? "Hide" : "Show"} details</button>
      {showLog && <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-bg p-2 font-mono text-[10px] text-muted">{j.log || "…"}</pre>}
    </div>
  );
}

function ConnTile({ s, busy, fallbacks, job, onConnect, onTest, onDisconnect, onRemove, onInstall, onLogin, onJobDone }: {
  s: AgentConn; busy: boolean; fallbacks: Model[]; job: SetupJob | null;
  onConnect: (model: string, fallback: string) => void; onTest: () => void; onDisconnect: () => void; onRemove: () => void;
  onInstall: () => void; onLogin: () => void; onJobDone: (j: SetupJob) => void;
}) {
  const jobRunning = job?.status === "running";
  const signIn = s.installed && s.can_login && (
    <Button size="sm" variant="secondary" disabled={busy || jobRunning} onClick={onLogin}><LogIn />Sign in</Button>);
  const [model, setModel] = useState(s.models[0]);
  const [fallback, setFallback] = useState("");
  return (
    <div className="flex flex-col rounded-lg border border-line p-4">
      <div className="flex items-center gap-2">
        <span className="font-medium">{s.label}</span>
        {s.custom && <Badge>custom</Badge>}
        <span className="ml-auto">
          {s.mine ? <Badge tone={s.status === "online" ? "ok" : "warn"}>{s.status === "online" ? "connected" : s.status}</Badge>
            : s.connected ? <Badge>other account</Badge> : s.installed ? <Badge tone="info">ready to connect</Badge> : <Badge>not installed</Badge>}
        </span>
      </div>
      <p className="mt-0.5 text-xs text-faint">Signs in with: {s.account}</p>
      {s.mine ? (
        <>
          <p className="mt-2 text-xs text-muted">{s.detail} · {s.apis.length} API{s.apis.length === 1 ? "" : "s"}</p>
          {s.error && <p className="mt-1 text-xs text-bad">{s.error}</p>}
          <div className="mt-auto flex flex-wrap gap-2 pt-3">
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => onConnect(model, "")}>
              {busy ? <Loader2 className="animate-spin" /> : <Plug />}New API</Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={onTest}><FlaskConical />Test</Button>
            {s.status !== "online" && signIn}
            <Button size="sm" variant="ghost" disabled={busy} onClick={onDisconnect}><Unplug />Disconnect</Button>
          </div>
        </>
      ) : !s.installed ? (
        <>
          {!s.can_install && <p className="mt-2 text-xs text-muted">{s.install_hint}</p>}
          <div className="mt-auto flex gap-2 pt-3">
            {s.can_install && <Button size="sm" disabled={busy || jobRunning} onClick={onInstall}><Download />Install</Button>}
            {s.custom && <Button size="sm" variant="ghost" onClick={onRemove}><Trash2 />Remove</Button>}
          </div>
        </>
      ) : !s.connected ? (
        <div className="mt-2 space-y-2">
          {s.models.length > 1 && (
            <Select value={model} onChange={(e) => setModel(e.target.value)} aria-label="Model">
              {s.models.map((m) => <option key={m} value={m}>{m}</option>)}
            </Select>
          )}
          <Select value={fallback} onChange={(e) => setFallback(e.target.value)} aria-label="Fallback model">
            <option value="">No fallback</option>
            {fallbacks.map((m) => <option key={m.id} value={m.name}>If busy or at its limit: {m.name}</option>)}
          </Select>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy} onClick={() => onConnect(model, fallback)}>
              {busy ? <Loader2 className="animate-spin" /> : <Plug />}Connect</Button>
            {signIn}
            <Button size="sm" variant="ghost" disabled={busy} onClick={onTest}><FlaskConical />Test</Button>
            {s.custom && <Button size="sm" variant="ghost" onClick={onRemove}><Trash2 />Remove</Button>}
          </div>
          {s.login_help && <p className="text-xs text-faint">{s.login_help}</p>}
        </div>
      ) : null}
      {job && <JobView key={job.id} job={job} onFinished={onJobDone} />}
    </div>
  );
}

function CustomAgentForm({ onAdded }: { onAdded: () => void }) {
  const [f, setF] = useState({ id: "", label: "", binary: "", args: "", output: "text", json_field: "result" });
  const [error, setError] = useState<string | null>(null);
  const add = async () => {
    setError(null);
    try {
      // one argument per line, so arguments with spaces stay intact
      await post("/api/subscriptions/custom", { ...f, args: f.args.split("\n").map((a) => a.trim()).filter(Boolean) });
      setF({ id: "", label: "", binary: "", args: "", output: "text", json_field: "result" }); onAdded();
    } catch (e) { setError((e as Error).message); }
  };
  return (
    <div className="space-y-3 rounded-lg border border-dashed border-line p-4">
      <p className="text-sm font-medium">Add another agent (any command-line AI agent)</p>
      <div className="grid gap-3 md:grid-cols-3">
        <Field label="Short id" hint="e.g. cursor"><Input value={f.id} onChange={(e) => setF({ ...f, id: e.target.value.toLowerCase() })} /></Field>
        <Field label="Name"><Input value={f.label} onChange={(e) => setF({ ...f, label: e.target.value })} placeholder="Cursor Agent" /></Field>
        <Field label="Program" hint="name on PATH or full path"><Input value={f.binary} onChange={(e) => setF({ ...f, binary: e.target.value })} placeholder="cursor-agent" /></Field>
      </div>
      <div className="grid gap-3 md:grid-cols-3">
        <Field label="Arguments, one per line" hint="{prompt} = the message (otherwise sent on stdin), {model} = model" className="md:col-span-2">
          <textarea className="h-24 w-full rounded-md border border-line bg-bg px-3 py-2 font-mono text-xs" value={f.args}
            onChange={(e) => setF({ ...f, args: e.target.value })} placeholder={"-p\n--output-format\njson\n{prompt}"} />
        </Field>
        <div className="space-y-3">
          <Field label="Output"><Select value={f.output} onChange={(e) => setF({ ...f, output: e.target.value })}>
            <option value="text">Plain text</option><option value="json">JSON</option></Select></Field>
          {f.output === "json" && <Field label="Answer field" hint="dot path, e.g. result"><Input value={f.json_field} onChange={(e) => setF({ ...f, json_field: e.target.value })} /></Field>}
        </div>
      </div>
      {error && <p className="text-xs text-bad">{error}</p>}
      <p className="text-xs text-faint">Only add programs you trust: the hub runs it in an empty folder for every request. Use its read-only / no-tools options if it has them.</p>
      <Button size="sm" disabled={!f.id || !f.label || !f.binary} onClick={add}><Plus />Add agent</Button>
    </div>
  );
}

/** Connect AI agents signed in to your own accounts and get a personal API for each. */
export function SubscriptionsCard({ onChanged, full = false }: { onChanged?: () => void; full?: boolean }) {
  const subs = useResource(() => get<AgentConn[]>("/api/subscriptions"), []);
  const models = useResource(() => get<Model[]>("/api/models"), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [fresh, setFresh] = useState<ApiKey | null>(null);
  const local = models.data?.filter((m) => !m.is_cloud && m.available) ?? [];
  const shown = full ? subs.data : subs.data?.filter((s) => s.mine || s.installed || s.can_install);

  const act = async (id: string, fn: () => Promise<void>) => {
    setBusy(id); setNote(null);
    try { await fn(); } catch (e) { setNote({ ok: false, text: (e as Error).message }); }
    finally { setBusy(null); subs.reload(); }
  };
  const connect = (s: AgentConn, model: string, fallback: string) => act(s.id, async () => {
    const r = await post<{ api: ApiKey; key: string }>(`/api/subscriptions/${s.id}/connect`,
      { model, ...(fallback ? { fallback_model: fallback } : {}) });
    setFresh({ ...r.api, key: r.key }); onChanged?.();
  });
  const test = (s: AgentConn) => act(s.id, async () => {
    const r = await post<{ ok: boolean; message: string }>(`/api/subscriptions/${s.id}/test`, {});
    setNote({ ok: r.ok, text: r.message });
  });
  const disconnect = (s: AgentConn) => {
    if (confirm(`Disconnect ${s.label}? Its APIs stop answering until you connect it again.`))
      act(s.id, async () => { await del(`/api/subscriptions/${s.id}`); onChanged?.(); });
  };
  const remove = (s: AgentConn) => act(s.id, async () => { await del(`/api/subscriptions/custom/${s.id}`); });
  const [jobs, setJobs] = useState<Record<string, SetupJob>>({});
  const startJob = (s: AgentConn, action: "install" | "login") => act(s.id, async () => {
    const j = await post<SetupJob>(`/api/subscriptions/${s.id}/${action}`, {});
    setJobs((x) => ({ ...x, [s.id]: j }));
  });
  const jobDone = (s: AgentConn, j: SetupJob) => {
    subs.reload();
    if (j.status !== "succeeded") return;
    if (j.action === "install") {
      setNote({ ok: true, text: `${s.label} installed.${s.can_login ? " Now click Sign in." : ""}` });
    } else {
      test(s);  // confirm the sign-in really works
    }
  };

  return (
    <Card className="mb-6">
      <CardHeader title="Your AI agents" description="Agents signed in to your own accounts (Claude, ChatGPT, Gemini, Qwen, Copilot, or any agent CLI), each with its own personal API."
        actions={!full ? <Link href="/connections" className="text-xs text-accent hover:underline">All connections</Link> : undefined} />
      <div className="space-y-3 p-5">
        {fresh && <NewKeyBanner api={fresh} onDone={() => setFresh(null)} />}
        {note && <p className={`rounded-md border px-3 py-2 text-sm ${note.ok ? "border-ok/30 bg-ok/5 text-ok" : "border-bad/30 bg-bad/5 text-bad"}`}>{note.text}</p>}
        {!full && !shown?.length && subs.data && (
          <p className="text-sm text-muted">No agent apps found on this Mac yet. <Link href="/connections" className="text-accent hover:underline">See how to connect one</Link>.</p>
        )}
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {shown?.map((s) => (
            <ConnTile key={s.id} s={s} busy={busy === s.id} fallbacks={local} job={jobs[s.id] ?? s.job}
              onConnect={(m, f) => connect(s, m, f)} onTest={() => test(s)} onDisconnect={() => disconnect(s)}
              onRemove={() => remove(s)} onInstall={() => startJob(s, "install")} onLogin={() => startJob(s, "login")}
              onJobDone={(j) => jobDone(s, j)} />
          ))}
        </div>
        {full && <CustomAgentForm onAdded={() => subs.reload()} />}
        <p className="flex items-start gap-1.5 text-xs text-faint"><CheckCircle2 className="mt-0.5 size-3.5 shrink-0" />
          Personal use only: these APIs run on your own plans, so use them from your own apps and devices and don&apos;t share the keys. The hub never sees your passwords or login tokens; it runs each official app, which is already signed in, in chat-only / read-only mode.</p>
      </div>
    </Card>
  );
}
