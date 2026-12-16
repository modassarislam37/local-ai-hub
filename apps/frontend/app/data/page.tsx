"use client";
import { Activity, Archive, Database, Gauge, HeartPulse, Layers, Route, Search, ShieldCheck, Wrench } from "lucide-react";
import { useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, Json, PageHeader, Stat, Table } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, post, qs } from "@/lib/api";
import { formatBytes, formatTime, timeAgo } from "@/lib/utils";

type Check = { check: string; status: "ok" | "warn" | "fail"; detail: string; fix?: string };
type Doctor = { status: "ok" | "warn" | "fail"; checks: Check[] };
type ModelStat = {
  provider: string | null; model: string | null; calls: number; failed: number; investigate: number;
  input_tokens: number; output_tokens: number; avg_ms: number; success_rate: number | null;
};
type Receipt = {
  id: number; ts: string; event_type: string; dispatch_id: string | null; actor: string; provider: string | null;
  model: string | null; status: string; decision: "accept" | "investigate" | "reject"; reason: string;
  duration_ms: number | null; payload: Record<string, unknown>; hash: string;
};
type DispatchRow = {
  dispatch_id: string; kind: string; title: string; state: string; attempt: number; progress: string;
  error: string; heartbeat_at: string | null; created_at: string;
};
type Backup = { name: string; bytes: number };
type Seals = { ok: boolean; seals: number; problem?: string; last?: { id: number; sealed_at: string } | null };
type Semantic = { enabled: boolean; model: string | null; memories: number; indexed: number };
type Explain = { class: string; candidates: { provider: string; model: string; score: number; why: string }[] };

const CHECK_TONE: Record<Check["status"], Tone> = { ok: "ok", warn: "warn", fail: "bad" };
const DECISION_TONE: Record<Receipt["decision"], Tone> = { accept: "ok", investigate: "warn", reject: "bad" };
const STATE_TONE: Record<string, Tone> = {
  queued: "neutral", running: "info", stalled: "warn", completed: "ok", failed: "bad", cancelled: "neutral",
};

export default function DataPage() {
  const doctor = useResource(() => get<Doctor>("/api/data/doctor"), []);
  const stats = useResource(() => get<ModelStat[]>("/api/ledger/stats"), [], ["log."]);
  const [decision, setDecision] = useState("");
  const receipts = useResource(() => get<Receipt[]>(`/api/ledger${qs({ limit: 50, decision })}`), [decision], ["log."]);
  const dispatches = useResource(() => get<DispatchRow[]>("/api/dispatches?limit=20"), [], ["lab."]);
  const backups = useResource(() => get<Backup[]>("/api/data/backups"), []);
  const seals = useResource(() => get<Seals>("/api/ledger/seals"), []);
  const semantic = useResource(() => get<Semantic>("/api/semantic/status"), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [openReceipt, setOpenReceipt] = useState<number | null>(null);
  const [restoring, setRestoring] = useState<string | null>(null);
  const [probe, setProbe] = useState("");
  const [explain, setExplain] = useState<Explain | null>(null);

  const run = async (label: string, fn: () => Promise<unknown>, after: () => void, message: (r: unknown) => string) => {
    setBusy(label); setErr(null); setNote(null);
    try {
      const r = await fn();
      setNote(message(r));
      after();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const totals = (stats.data ?? []).reduce(
    (a, s) => ({ calls: a.calls + s.calls, failed: a.failed + s.failed, tokens: a.tokens + s.input_tokens + s.output_tokens }),
    { calls: 0, failed: 0, tokens: 0 },
  );

  return (
    <>
      <PageHeader
        title="Data & Ledger"
        description="Database health, the tamper-evident receipt ledger, orchestrated work, smart routing and backups."
        actions={<>
          <Button variant="secondary" disabled={!!busy} onClick={() => run("fix", () => post("/api/data/fix"),
            () => { doctor.reload(); seals.reload(); }, () => "Repairs done: leases reconciled, search index rebuilt, WAL checkpointed, ledger sealed.")}>
            <Wrench />Run safe repairs
          </Button>
          <Button disabled={!!busy} onClick={() => run("backup", () => post<Backup>("/api/data/backups"),
            () => { backups.reload(); doctor.reload(); }, (r) => `Backup written: ${(r as Backup).name}`)}>
            <Archive />Back up now
          </Button>
        </>}
      />
      <ErrorNote className="mb-4">{err ?? doctor.error}</ErrorNote>
      {note && <div className="mb-4 rounded-md border border-ok/30 bg-ok/10 px-3 py-2 text-sm text-ok">{note}</div>}

      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Health" icon={<HeartPulse />} value={doctor.data ? doctor.data.status.toUpperCase() : "…"}
          sub={doctor.data ? `${doctor.data.checks.filter((c) => c.status === "ok").length}/${doctor.data.checks.length} checks ok` : undefined} />
        <Stat label="Model calls" icon={<Activity />} value={totals.calls.toLocaleString()}
          sub={totals.calls ? `${(((totals.calls - totals.failed) / totals.calls) * 100).toFixed(1)}% succeeded` : "none yet"} />
        <Stat label="Tokens" icon={<Gauge />} value={totals.tokens.toLocaleString()} sub="reported by providers" />
        <Stat label="Ledger" icon={<ShieldCheck />} value={seals.data ? (seals.data.ok ? "Intact" : "Broken") : "…"}
          sub={seals.data?.seals ? `${seals.data.seals} seals, last ${timeAgo(seals.data.last?.sealed_at)}` : "not sealed yet"} />
      </div>

      <div className="grid gap-6 xl:grid-cols-2">
        <Card>
          <CardHeader title="Health checks" description="Same report as ./scripts/doctor.sh" />
          {doctor.data && (
            <ul className="divide-y divide-line text-sm">
              {doctor.data.checks.map((c) => (
                <li key={c.check} className="flex items-start gap-3 px-4 py-2.5">
                  <Badge tone={CHECK_TONE[c.status]} className="w-12 justify-center">{c.status}</Badge>
                  <div className="min-w-0">
                    <div className="font-medium">{c.check}</div>
                    <div className="text-xs text-muted">{c.detail}</div>
                    {c.fix && <div className="mt-0.5 text-xs text-faint">→ {c.fix}</div>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card>
          <CardHeader title="Model performance" description="From receipts: what the smart router learns from" />
          {!stats.data?.length ? <Empty icon={<Activity />} title="No model calls recorded yet" /> : (
            <Table>
              <thead><tr><th>Model</th><th>Calls</th><th>Success</th><th>Avg</th><th>Tokens</th></tr></thead>
              <tbody>
                {stats.data.map((s) => (
                  <tr key={`${s.provider}/${s.model}`}>
                    <td><div className="font-medium">{s.model}</div><div className="text-xs text-faint">{s.provider}</div></td>
                    <td className="tabular-nums">{s.calls}</td>
                    <td><Badge tone={s.success_rate === null ? "neutral" : s.success_rate >= 0.95 ? "ok" : s.success_rate >= 0.8 ? "warn" : "bad"}>
                      {s.success_rate === null ? "–" : `${(s.success_rate * 100).toFixed(0)}%`}</Badge></td>
                    <td className="tabular-nums">{(s.avg_ms / 1000).toFixed(1)}s</td>
                    <td className="tabular-nums">{(s.input_tokens + s.output_tokens).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>

        <Card>
          <CardHeader title="Smart router" description='Use the model name "auto" anywhere; see what it would pick' />
          <CardBody>
            <form className="flex gap-2" onSubmit={async (e) => {
              e.preventDefault();
              if (!probe.trim()) return;
              try { setExplain(await get<Explain>(`/api/router/explain${qs({ text: probe })}`)); } catch (x) { setErr(String(x)); }
            }}>
              <Input placeholder="Type a request, e.g. fix this python error" value={probe} onChange={(e) => setProbe(e.target.value)} />
              <Button type="submit" variant="secondary"><Route />Explain</Button>
            </form>
            {explain && (
              <div className="mt-3 text-sm">
                <div className="mb-2">Task class: <Badge tone="accent">{explain.class}</Badge>
                  {explain.class === "private" && <span className="ml-2 text-xs text-muted">local models only</span>}</div>
                {!explain.candidates.length ? <p className="text-muted">No online model qualifies.</p> : (
                  <ol className="space-y-1">
                    {explain.candidates.slice(0, 5).map((c, i) => (
                      <li key={`${c.provider}/${c.model}`} className="flex items-baseline gap-2">
                        <span className="w-4 text-faint">{i + 1}.</span>
                        <span className="font-medium">{c.model}</span>
                        <span className="text-xs text-faint">{c.provider} · score {c.score} · {c.why}</span>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Semantic memory search" description="Local embeddings blended with keyword search"
            actions={<Button size="sm" variant="secondary" disabled={!!busy} onClick={() => run("reindex",
              () => post<{ indexed: number; skipped?: string; error?: string }>("/api/semantic/reindex"), semantic.reload,
              (r) => { const x = r as { indexed: number; skipped?: string; error?: string }; return x.skipped ?? x.error ?? `Indexed ${x.indexed} memories.`; })}>
              <Search />Index now</Button>} />
          <CardBody className="text-sm">
            {semantic.data && (semantic.data.model ? (
              <>
                <div>Model: <span className="font-medium">{semantic.data.model}</span></div>
                <div className="mt-1 text-muted">{semantic.data.indexed} of {semantic.data.memories} memories indexed
                  {!semantic.data.enabled && " (turned off in Settings)"}</div>
                <div className="mt-2 h-1.5 overflow-hidden rounded bg-panel-2">
                  <div className="h-full bg-accent" style={{ width: `${semantic.data.memories ? (100 * semantic.data.indexed) / semantic.data.memories : 0}%` }} />
                </div>
              </>
            ) : (
              <p className="text-muted">No local embedding model found. Run <code className="rounded bg-panel-2 px-1">ollama pull nomic-embed-text</code>; search keeps working with keywords meanwhile.</p>
            ))}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Orchestrated work" description="Dispatches with leases: quiet work is marked stalled, not left busy" />
          {!dispatches.data?.length ? <Empty icon={<Layers />} title="No dispatches yet">Lab missions run as dispatches.</Empty> : (
            <Table>
              <thead><tr><th>Work</th><th>State</th><th>Last heartbeat</th></tr></thead>
              <tbody>
                {dispatches.data.map((d) => (
                  <tr key={d.dispatch_id}>
                    <td><div className="font-medium">{d.title || d.kind}</div>
                      <div className="text-xs text-faint">{d.kind} · {d.progress || d.dispatch_id}{d.attempt > 1 ? ` · attempt ${d.attempt}` : ""}</div>
                      {d.error && <div className="text-xs text-bad">{d.error}</div>}</td>
                    <td><Badge tone={STATE_TONE[d.state] ?? "neutral"}>{d.state}</Badge></td>
                    <td className="text-xs text-muted">{d.heartbeat_at ? timeAgo(d.heartbeat_at) : "–"}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>

        <Card>
          <CardHeader title="Backups" description="Taken before every upgrade and on a schedule (Settings)" />
          {!backups.data?.length ? <Empty icon={<Database />} title="No backups yet" /> : (
            <Table>
              <thead><tr><th>Backup</th><th>Size</th><th /></tr></thead>
              <tbody>
                {backups.data.map((b) => (
                  <tr key={b.name}>
                    <td className="font-mono text-xs">{b.name}</td>
                    <td className="text-xs text-muted">{formatBytes(b.bytes)}</td>
                    <td className="text-right"><Button size="sm" variant="ghost" onClick={() => setRestoring(b.name)}>Restore</Button></td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader title="Receipt ledger" description="Append-only and hash-chained. Metadata only: never prompts or replies."
          actions={<>
            {(["", "accept", "investigate", "reject"] as const).map((d) => (
              <Button key={d || "all"} size="sm" variant={decision === d ? "default" : "ghost"} onClick={() => setDecision(d)}>{d || "all"}</Button>
            ))}
            <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => run("seal", () => post<Seals>("/api/ledger/seal"),
              seals.reload, (r) => ((r as Seals).ok ? `Sealed. ${(r as Seals).seals} seals all match.` : `Problem: ${(r as Seals).problem}`))}>
              <ShieldCheck />Seal & verify</Button>
          </>} />
        {seals.data && !seals.data.ok && <ErrorNote className="mx-4 mb-3">{seals.data.problem}</ErrorNote>}
        {!receipts.data?.length ? <Empty icon={<ShieldCheck />} title="No receipts" /> : (
          <ul className="divide-y divide-line font-mono text-xs">
            {receipts.data.map((r) => (
              <li key={r.id}>
                <button className="flex w-full cursor-pointer items-center gap-3 px-4 py-2 text-left hover:bg-panel-2/50"
                  onClick={() => setOpenReceipt(openReceipt === r.id ? null : r.id)}>
                  <span className="w-40 shrink-0 text-faint">{formatTime(r.ts)}</span>
                  <Badge tone={DECISION_TONE[r.decision]} className="w-20 justify-center">{r.decision}</Badge>
                  <span className="w-44 shrink-0 truncate text-muted">{r.event_type}</span>
                  <span className="flex-1 truncate font-sans text-[13px]">{[r.model, r.reason !== "ok" ? r.reason : null].filter(Boolean).join(" · ")}</span>
                  <span className="shrink-0 text-faint">{r.duration_ms != null ? `${r.duration_ms} ms` : ""}</span>
                </button>
                {openReceipt === r.id && <div className="px-4 pb-3"><Json value={r} /></div>}
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Dialog open={!!restoring} onClose={() => setRestoring(null)} title="Restore this backup?">
        <p className="text-sm text-muted">
          All current data is replaced by <span className="font-mono text-fg">{restoring}</span>. A backup of the current state is
          taken first, so you can undo this by restoring that one.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setRestoring(null)}>Cancel</Button>
          <Button variant="danger" disabled={!!busy} onClick={() => {
            const name = restoring!;
            setRestoring(null);
            run("restore", () => post<{ safety_backup: string }>("/api/data/restore", { name, confirm: true }),
              () => { backups.reload(); doctor.reload(); receipts.reload(); stats.reload(); seals.reload(); },
              (r) => `Restored ${name}. The previous state was saved as ${(r as { safety_backup: string }).safety_backup}.`);
          }}>Restore</Button>
        </div>
      </Dialog>
    </>
  );
}
