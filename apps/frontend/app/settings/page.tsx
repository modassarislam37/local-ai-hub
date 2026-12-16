"use client";
import { Save, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Select, Switch } from "@/components/ui/form";
import { ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, patch, type SettingsResponse } from "@/lib/api";
import { ModelOptions, useModelChoices } from "@/components/model-options";
import { cn } from "@/lib/utils";

const MODES = [
  { id: "supervised", title: "Supervised", desc: "Every tool execution waits for your approval. Default and safest." },
  { id: "controlled", title: "Controlled autonomy", desc: "Low-risk tools (read, list, search) run automatically. Medium-risk needs approval unless pre-approved for the agent. High-risk (write, commands) always needs approval." },
  { id: "restricted", title: "Restricted autonomy", desc: "Unattended: agents may only use tools you pre-approved for them; everything else is denied outright, never asked." },
];

export default function SettingsPage() {
  const s = useResource(() => get<SettingsResponse>("/api/settings"), []);
  const choices = useModelChoices();
  const [v, setV] = useState<Record<string, unknown>>({});
  const [saved, setSaved] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (s.data) setV(s.data.values); }, [s.data]);
  const set = (k: string, val: unknown) => { setV((x) => ({ ...x, [k]: val })); setSaved(false); };

  const save = async () => {
    setErr(null);
    const changed = Object.fromEntries(Object.entries(v).filter(([k, val]) => JSON.stringify(val) !== JSON.stringify(s.data?.values[k])));
    try { await patch("/api/settings", { values: changed }); await s.reload(); setSaved(true); } catch (e) { setErr((e as Error).message); }
  };
  const num = (k: string) => (
    <Input type="number" value={String(v[k] ?? "")} onChange={(e) => set(k, Number(e.target.value))} />
  );

  if (!s.data) return <ErrorNote>{s.error}</ErrorNote>;
  const env = s.data.environment;
  return (
    <>
      <PageHeader title="Settings" description="Stored in the local database and applied immediately."
        actions={<Button onClick={save}><Save />{saved ? "Saved" : "Save changes"}</Button>} />
      <ErrorNote className="mb-4">{err}</ErrorNote>
      <div className="grid gap-6 xl:grid-cols-2">
        <Card className="xl:col-span-2">
          <CardHeader title={<span className="flex items-center gap-2"><ShieldCheck className="size-4 text-accent" />Autonomy</span>}
            description="Global default. Agents and individual tasks can override it." />
          <CardBody className="grid gap-3 md:grid-cols-3">
            {MODES.map((m) => (
              <button key={m.id} onClick={() => set("autonomy_mode", m.id)}
                className={cn("cursor-pointer rounded-lg border p-4 text-left transition-colors", v.autonomy_mode === m.id ? "border-accent bg-accent/10" : "border-line hover:border-line-strong")}>
                <div className="text-sm font-medium">{m.title}</div>
                <p className="mt-1 text-xs leading-relaxed text-muted">{m.desc}</p>
              </button>
            ))}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Models" />
          <CardBody className="space-y-4">
            <Field label="Default model" hint="Used when neither the conversation, task nor agent specifies one.">
              <Select value={v.default_model ? `${v.default_provider_id ?? ""}::${v.default_model}` : ""} onChange={(e) => {
                const [pid, ...n] = e.target.value.split("::");
                set("default_model", n.join("::") || null); set("default_provider_id", pid ? Number(pid) : null);
              }}>
                <option value="">First available model</option>
                <ModelOptions models={choices.models} routes={choices.routes} />
              </Select>
            </Field>
            <Field label="Memories retrieved per chat message">{num("chat_memory_top_k")}</Field>
            <label className="flex items-center justify-between gap-4 rounded-lg border border-line px-3 py-2.5 text-sm">
              <span>Let reasoning models think<span className="block text-xs text-muted">For qwen3, deepseek-r1 and similar models in chat and the API. Better answers, but slower; the reasoning isn&apos;t shown. Tasks always run without thinking.</span></span>
              <Switch checked={!!v.model_thinking} onChange={(x) => set("model_thinking", x)} />
            </label>
            <label className="flex items-center justify-between gap-4 rounded-lg border border-line px-3 py-2.5 text-sm">
              <span>Allow cloud models in tasks<span className="block text-xs text-muted">Tasks read files in your approved folders. With a cloud model, that content is sent off this device. Routes skip cloud targets while this is off.</span></span>
              <Switch checked={!!v.cloud_models_in_tasks} onChange={(x) => set("cloud_models_in_tasks", x)} />
            </label>
            <label className="flex items-center justify-between gap-4 rounded-lg border border-line px-3 py-2.5 text-sm">
              <span>API gateway (OpenAI + Anthropic compatible)<span className="block text-xs text-muted">Serve local models at /v1 to apps holding an API key (see My APIs).</span></span>
              <Switch checked={v.api_gateway_enabled !== false} onChange={(x) => set("api_gateway_enabled", x)} />
            </label>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Limits & safety" />
          <CardBody className="grid grid-cols-2 gap-4">
            <Field label="Default max tool calls per task">{num("task_max_steps")}</Field>
            <Field label="Task time limit (s)">{num("task_timeout_seconds")}</Field>
            <Field label="Tool timeout (s)">{num("tool_timeout_seconds")}</Field>
            <Field label="Approval expiry (s)">{num("approval_timeout_seconds")}</Field>
            <Field label="File read limit (bytes)">{num("file_read_limit_bytes")}</Field>
            <Field label="Command output limit (chars)">{num("command_output_limit")}</Field>
            <label className="col-span-2 flex items-center justify-between rounded-lg border border-line px-3 py-2.5 text-sm">
              <span>Auto-resume safely resumable tasks on startup<span className="block text-xs text-muted">Tasks with an interrupted side-effecting step are never auto-resumed.</span></span>
              <Switch checked={!!v.auto_resume_tasks} onChange={(x) => set("auto_resume_tasks", x)} />
            </label>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Smart features" description="Lab review gate, semantic search and long-chat compression." />
          <CardBody className="grid grid-cols-2 gap-4">
            <Field label="Lab mission review" hint="A second model checks the final report.">
              <Select value={String(v.lab_review_mode ?? "advisory")} onChange={(e) => set("lab_review_mode", e.target.value)}>
                <option value="off">Off</option>
                <option value="advisory">Advisory (record the verdict)</option>
                <option value="blocking">Blocking (a FAIL fails the mission)</option>
              </Select>
            </Field>
            <Field label="Reviewer model" hint="Empty = best model other than the author.">
              <Input value={String(v.lab_review_model ?? "")} onChange={(e) => set("lab_review_model", e.target.value)} placeholder="automatic" />
            </Field>
            <Field label="Embedding model" hint="Empty = nomic-embed-text, mxbai-embed-large, … if pulled.">
              <Input value={String(v.embedding_model ?? "")} onChange={(e) => set("embedding_model", e.target.value)} placeholder="automatic" />
            </Field>
            <Field label="Compress chats after N messages" hint="0 = off. Summarises into a linked continuation.">{num("auto_compress_after_messages")}</Field>
            <label className="col-span-2 flex items-center justify-between rounded-lg border border-line px-3 py-2.5 text-sm">
              <span>Semantic memory search<span className="block text-xs text-muted">Find memories by meaning with a local embedding model; memory text never leaves this device.</span></span>
              <Switch checked={v.semantic_search !== false} onChange={(x) => set("semantic_search", x)} />
            </label>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Knowledge base" description="Passages from your documents added to chats. Manage documents on the Knowledge page." />
          <CardBody className="grid grid-cols-2 gap-4">
            <Field label="Passages per chat message" hint="0 = never add passages automatically.">{num("knowledge_top_k")}</Field>
            <label className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2.5 text-sm">
              <span>Allow cloud models to see documents<span className="block text-xs text-muted">Off: chats on cloud models (and cloud teachers in Training) get no passages, so your files stay on this machine.</span></span>
              <Switch checked={v.knowledge_cloud === true} onChange={(x) => set("knowledge_cloud", x)} />
            </label>
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Backups" description="Backups are also taken before every schema upgrade. Restore on Data & Ledger." />
          <CardBody className="grid grid-cols-2 gap-4">
            <Field label="Back up every N hours" hint="0 = off">{num("backup_interval_hours")}</Field>
            <Field label="Backups to keep">{num("backup_keep")}</Field>
          </CardBody>
        </Card>

        <Card className="xl:col-span-2">
          <CardHeader title="Environment" description="Set via HUB_* environment variables or backend/.env; requires restart." />
          <CardBody className="grid gap-3 text-sm md:grid-cols-2">
            {[["Bind address", `${env.host}:${env.port}`], ["Data directory", env.data_dir], ["Database", env.database],
              ["Runtime discovery", env.discovery_enabled ? "enabled" : "disabled"],
              ["Test provider", env.test_provider_enabled ? "enabled (not a real model)" : "disabled"]].map(([k, val]) => (
              <div key={k}><div className="text-xs text-faint">{k}</div><div className="mt-0.5 break-all font-mono text-xs">{val}</div></div>
            ))}
          </CardBody>
        </Card>
      </div>
    </>
  );
}
