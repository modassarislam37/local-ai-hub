"use client";
import { AlertTriangle, ArrowRight, Check, Loader2, Play, Send, Sparkles, Terminal, X } from "lucide-react";
import Link from "next/link";
import { useRef, useState, type FormEvent } from "react";
import { CopyButton } from "@/components/api-key";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/form";
import { post } from "@/lib/api";
import { cn } from "@/lib/utils";

export type Proposal = {
  command: string; args: Record<string, unknown>; preview: string; mutating: boolean; dangerous: boolean;
  secret_fields: string[]; error: string | null;
};
export type RunResult = {
  ok: boolean; command: string; message: string; data?: unknown; key?: string; link?: string;
};
type Plan = { reply: string | null; actions: Proposal[]; via: string };
type Entry = { id: number; input: string; reply?: string | null; via?: string; error?: string; actions: ActionState[] };
type ActionState = { p: Proposal; status: "pending" | "running" | "done" | "dismissed"; result?: RunResult; secrets: Record<string, string> };

const CHIPS = ["/help", "/agents", "/apis", "/models", "/approvals", "/mind"];
const EXAMPLES = [
  "create an agent called Support Bot that answers customer questions, and give it an API",
  "connect General Assistant to a new API that can read the Local Mind",
  "disable all APIs for Support Bot",
  "merge every API into the mind and distill it",
];

export async function runCommand(command: string, args: Record<string, unknown>): Promise<RunResult> {
  return post<RunResult>("/api/commands/run", { command, args });
}

function DataView({ data }: { data: unknown }) {
  if (Array.isArray(data) && data.length && typeof data[0] === "object") {
    const cols = Object.keys(data[0] as object);
    return (
      <div className="mt-2 overflow-x-auto rounded-md border border-line">
        <table className="w-full text-left text-xs">
          <thead><tr>{cols.map((c) => <th key={c} className="px-3 py-1.5 font-medium text-faint">{c}</th>)}</tr></thead>
          <tbody>{(data as Record<string, unknown>[]).map((row, i) => (
            <tr key={i} className="border-t border-line">{cols.map((c) => (
              <td key={c} className="px-3 py-1.5 text-muted">{typeof row[c] === "object" ? JSON.stringify(row[c]) : String(row[c] ?? "—")}</td>
            ))}</tr>
          ))}</tbody>
        </table>
      </div>
    );
  }
  if (Array.isArray(data) && !data.length) return <p className="mt-1 text-xs text-faint">Nothing here.</p>;
  if (data == null) return null;
  return <pre className="mt-2 max-h-60 overflow-auto rounded-md border border-line bg-bg p-2 font-mono text-[11px] text-muted">{JSON.stringify(data, null, 2)}</pre>;
}

export function ResultView({ r }: { r: RunResult }) {
  return (
    <div className={cn("rounded-lg border px-3 py-2 text-sm", r.ok ? "border-line" : "border-bad/30 bg-bad/5")}>
      <div className="flex items-start gap-2">
        {r.ok ? <Check className="mt-0.5 size-4 shrink-0 text-ok" /> : <AlertTriangle className="mt-0.5 size-4 shrink-0 text-bad" />}
        <span className="flex-1">{r.message}</span>
        {r.link && <Link href={r.link} className="flex shrink-0 items-center gap-1 text-xs text-accent hover:underline">Open<ArrowRight className="size-3" /></Link>}
      </div>
      {r.key && (
        <div className="mt-2 flex items-center gap-2">
          <code className="flex-1 truncate rounded-md border border-ok/30 bg-ok/5 px-2 py-1 font-mono text-xs">{r.key}</code>
          <CopyButton text={r.key} />
        </div>
      )}
      <DataView data={r.data} />
    </div>
  );
}

function ActionCard({ a, onRun, onDismiss, onSecret }: {
  a: ActionState; onRun: () => void; onDismiss: () => void; onSecret: (f: string, v: string) => void;
}) {
  if (a.status === "dismissed") return <p className="text-xs text-faint line-through">{a.p.preview}</p>;
  if (a.result) return <ResultView r={a.result} />;
  const missingSecret = a.p.secret_fields.some((f) => !a.secrets[f]);
  return (
    <div className={cn("rounded-lg border px-3 py-2", a.p.dangerous ? "border-bad/40 bg-bad/5" : "border-accent/30 bg-accent/5")}>
      <div className="flex items-center gap-2">
        <Badge tone={a.p.dangerous ? "bad" : "accent"} className="font-mono">{a.p.command}</Badge>
        <span className="min-w-0 flex-1 truncate text-sm">{a.p.preview}</span>
      </div>
      {a.p.error && <p className="mt-1 text-xs text-bad">Can&apos;t run: {a.p.error}</p>}
      {a.p.secret_fields.map((f) => (
        <Input key={f} type="password" autoComplete="off" placeholder={`${f.replace("_", " ")} (stored in your Keychain, never sent to a model)`}
          className="mt-2" value={a.secrets[f] ?? ""} onChange={(e) => onSecret(f, e.target.value)} />
      ))}
      {!a.p.error && (
        <div className="mt-2 flex gap-2">
          <Button size="sm" variant={a.p.dangerous ? "danger" : "default"} onClick={onRun} disabled={a.status === "running" || missingSecret}>
            {a.status === "running" ? <Loader2 className="animate-spin" /> : <Play />}{a.p.dangerous ? "Confirm" : "Run"}
          </Button>
          <Button size="sm" variant="ghost" onClick={onDismiss}><X />Dismiss</Button>
        </div>
      )}
    </div>
  );
}

/** One box to command the whole hub: /slash shortcuts or plain English (planned by a local model). */
export function CommandCenter({ onChanged }: { onChanged?: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [entries, setEntries] = useState<Entry[]>([]);
  const seq = useRef(0);

  const update = (id: number, i: number, patchA: Partial<ActionState>) =>
    setEntries((es) => es.map((e) => e.id !== id ? e : { ...e, actions: e.actions.map((a, j) => j === i ? { ...a, ...patchA } : a) }));

  const execute = async (id: number, i: number, a: ActionState) => {
    update(id, i, { status: "running" });
    let result: RunResult;
    try { result = await runCommand(a.p.command, { ...a.p.args, ...a.secrets }); }
    catch (e) { result = { ok: false, command: a.p.command, message: (e as Error).message }; }
    update(id, i, { status: "done", result, secrets: {} });
    if (a.p.mutating) onChanged?.();
  };

  const submit = async (e?: FormEvent, override?: string) => {
    e?.preventDefault();
    const input = (override ?? text).trim();
    if (!input) return;
    setText(""); setBusy(true);
    const id = ++seq.current;
    setEntries((es) => [{ id, input, actions: [] }, ...es].slice(0, 30));
    try {
      const plan = await post<Plan>("/api/commands/plan", { text: input });
      const actions: ActionState[] = plan.actions.map((p) => ({ p, status: "pending", secrets: {} }));
      setEntries((es) => es.map((x) => x.id === id ? { ...x, reply: plan.reply, via: plan.via, actions } : x));
      // Read-only commands run immediately; anything that changes the hub waits for a click.
      actions.forEach((a, i) => { if (!a.p.mutating && !a.p.error) execute(id, i, a); });
    } catch (err) {
      setEntries((es) => es.map((x) => x.id === id ? { ...x, error: (err as Error).message } : x));
    } finally { setBusy(false); }
  };

  return (
    <Card className="mb-6">
      <form onSubmit={submit} className="flex items-center gap-2 border-b border-line p-4">
        <Terminal className="size-4 shrink-0 text-accent" />
        <Input value={text} onChange={(e) => setText(e.target.value)} disabled={busy} className="flex-1 border-0 bg-transparent text-base focus-visible:ring-0"
          placeholder="Command the hub: “connect Support Bot to a new API” or /connect Support Bot" aria-label="Command" />
        <Button type="submit" disabled={busy || !text.trim()}>{busy ? <Loader2 className="animate-spin" /> : <Send />}Go</Button>
      </form>
      <div className="flex flex-wrap items-center gap-1.5 px-4 py-2.5">
        {CHIPS.map((c) => (
          <button key={c} onClick={() => submit(undefined, c)} className="cursor-pointer rounded-md border border-line px-2 py-0.5 font-mono text-xs text-muted hover:border-accent hover:text-fg">{c}</button>
        ))}
        {!entries.length && EXAMPLES.slice(0, 2).map((x) => (
          <button key={x} onClick={() => setText(x)} className="flex cursor-pointer items-center gap-1 rounded-md px-2 py-0.5 text-xs text-faint hover:text-fg">
            <Sparkles className="size-3" />{x}
          </button>
        ))}
      </div>
      {!!entries.length && (
        <div className="max-h-[32rem] space-y-4 overflow-y-auto border-t border-line px-4 py-4">
          {entries.map((e) => (
            <div key={e.id} className="space-y-2">
              <div className="flex items-center gap-2 text-sm">
                <span className="font-mono text-xs text-faint">›</span><span className="font-medium">{e.input}</span>
                {e.via && e.via !== "slash" && <span className="text-[11px] text-faint">planned by {e.via}</span>}
              </div>
              {e.reply && <p className="text-sm text-muted">{e.reply}</p>}
              {e.error && <ResultView r={{ ok: false, command: "", message: e.error }} />}
              {!e.error && !e.actions.length && e.reply !== undefined && <p className="text-xs text-faint">No actions.</p>}
              {e.reply === undefined && !e.error && <p className="flex items-center gap-1.5 text-xs text-faint"><Loader2 className="size-3 animate-spin" />Planning…</p>}
              {e.actions.map((a, i) => (
                <ActionCard key={i} a={a} onRun={() => execute(e.id, i, a)} onDismiss={() => update(e.id, i, { status: "dismissed" })}
                  onSecret={(f, v) => update(e.id, i, { secrets: { ...a.secrets, [f]: v } })} />
              ))}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
