"use client";
import { Boxes, Cloud, KeyRound, Plug, Plus, RefreshCw, Star, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, StatusBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Select, Switch } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader, Table } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, type Model, type Preset, type Provider, type SettingsResponse } from "@/lib/api";
import { formatBytes, timeAgo } from "@/lib/utils";

type TestResult = { ok: boolean; latency_ms: number | null; version: string | null; error: string | null;
  generation?: { ok: boolean; reply?: string; error?: string } };

function ProviderCard({ p, models, onChange }: { p: Provider; models: Model[]; onChange: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [testModel, setTestModel] = useState("");
  const [newKey, setNewKey] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const run = async (name: string, fn: () => Promise<unknown>) => {
    setBusy(name); setErr(null);
    try { await fn(); onChange(); } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  };
  return (
    <Card>
      <CardHeader
        title={<span className="flex items-center gap-2">{p.name}{p.kind === "test" && <Badge tone="accent">test only</Badge>}
          {p.is_cloud ? <Badge tone="info"><Cloud className="size-3" />cloud</Badge> : p.kind !== "test" && <Badge tone="ok">local</Badge>}
          {p.has_secret && <Badge><KeyRound className="size-3" />key in Keychain</Badge>}</span>}
        description={<span className="font-mono">{p.kind} · {p.base_url}</span>}
        actions={<StatusBadge status={p.status} />}
      />
      <CardBody className="space-y-3 text-sm">
        <div className="grid grid-cols-3 gap-3 text-xs">
          <div><div className="text-faint">Version</div><div className="mt-0.5">{p.version ?? "—"}</div></div>
          <div><div className="text-faint">Latency</div><div className="mt-0.5">{p.latency_ms != null ? `${p.latency_ms.toFixed(0)} ms` : "—"}</div></div>
          <div><div className="text-faint">Checked</div><div className="mt-0.5">{timeAgo(p.last_checked_at)}</div></div>
        </div>
        {p.last_error && <ErrorNote>{p.last_error}</ErrorNote>}
        {p.kind === "ollama" && p.status !== "online" && (
          <p className="text-xs text-muted">Start Ollama (<code className="font-mono">ollama serve</code> or the desktop app) and pull a model, e.g. <code className="font-mono">ollama pull llama3.2</code>.</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" disabled={!!busy}
            onClick={() => run("refresh", () => post(`/api/providers/${p.id}/refresh`))}>
            <RefreshCw className={busy === "refresh" ? "animate-spin" : ""} />Refresh models
          </Button>
          <Select className="h-7 w-48 text-xs" value={testModel} onChange={(e) => setTestModel(e.target.value)}>
            <option value="">Health check only</option>
            {models.map((m) => <option key={m.id} value={m.name}>Generate with {m.name}</option>)}
          </Select>
          <Button size="sm" variant="secondary" disabled={!!busy}
            onClick={() => run("test", async () => setTest(await post<TestResult>(`/api/providers/${p.id}/test${testModel ? `?model=${encodeURIComponent(testModel)}` : ""}`)))}>
            <Plug />{busy === "test" ? "Testing…" : "Test connection"}
          </Button>
          <div className="ml-auto flex items-center gap-2 text-xs text-muted">
            Enabled <Switch checked={p.enabled} onChange={(v) => run("toggle", () => patch(`/api/providers/${p.id}`, { enabled: v }))} />
            {!p.auto_discovered && (
              <Button size="icon" variant="ghost" title="Remove provider" onClick={() => run("del", () => del(`/api/providers/${p.id}`))}><Trash2 /></Button>
            )}
          </div>
        </div>
        {p.is_cloud && (
          <div className="flex gap-2">
            <Input type="password" className="h-7 text-xs" placeholder={p.has_secret ? "Replace API key…" : "Paste API key…"} value={newKey} onChange={(e) => setNewKey(e.target.value)} />
            <Button size="sm" variant="secondary" disabled={!newKey || !!busy}
              onClick={() => run("key", async () => { await patch(`/api/providers/${p.id}`, { api_key: newKey }); setNewKey(""); })}>Save key</Button>
          </div>
        )}
        {test && (
          <div className={`rounded-md border px-3 py-2 text-xs ${test.ok ? "border-ok/30 bg-ok/5 text-ok" : "border-bad/30 bg-bad/5 text-bad"}`}>
            {test.ok ? "Connection OK" : `Failed: ${test.error ?? test.generation?.error}`}
            {test.latency_ms != null && ` · ${test.latency_ms.toFixed(0)} ms`}
            {test.generation?.ok && <div className="mt-1 text-muted">Model replied: “{test.generation.reply}”</div>}
          </div>
        )}
        <ErrorNote>{err}</ErrorNote>
      </CardBody>
    </Card>
  );
}

export default function ModelsPage() {
  const providers = useResource(() => get<Provider[]>("/api/providers"), [], ["provider."]);
  const models = useResource(() => get<Model[]>("/api/models?include_unavailable=true"), [], ["provider."]);
  const settings = useResource(() => get<SettingsResponse>("/api/settings"), []);
  const [discovering, setDiscovering] = useState(false);
  const [adding, setAdding] = useState(false);
  const presets = useResource(() => get<Preset[]>("/api/providers/presets"), []);
  const [mode, setMode] = useState<"cloud" | "local">("cloud");
  const [presetId, setPresetId] = useState("anthropic");
  const [apiKey, setApiKey] = useState("");
  const [form, setForm] = useState({ name: "", kind: "openai_compat", base_url: "http://127.0.0.1:1234/v1", api_key_env: "" });
  const preset = presets.data?.find((x) => x.id === presetId);
  const [addErr, setAddErr] = useState<string | null>(null);
  const reloadAll = () => { providers.reload(); models.reload(); settings.reload(); };
  const defaultModel = settings.data?.values.default_model as string | null;

  const discover = async () => {
    setDiscovering(true);
    try { await post("/api/providers/discover"); reloadAll(); } finally { setDiscovering(false); }
  };
  const addProvider = async () => {
    setAddErr(null);
    try {
      if (mode === "cloud" && preset) {
        await post("/api/providers", { name: form.name || preset.name, kind: preset.kind, base_url: preset.base_url, api_key: apiKey });
      } else {
        await post("/api/providers", { ...form, api_key_env: form.api_key_env || null, api_key: apiKey || null });
      }
      setAdding(false); setApiKey(""); setForm({ ...form, name: "" }); reloadAll();
    } catch (e) { setAddErr((e as Error).message); }
  };
  const setDefault = async (m: Model) => {
    await patch("/api/settings", { values: { default_model: m.name, default_provider_id: m.provider_id } });
    settings.reload();
  };

  return (
    <>
      <PageHeader title="Models" description="Local inference runtimes discovered on this machine and the models they serve."
        actions={<>
          <Button variant="secondary" onClick={() => setAdding(true)}><Plus />Connect AI provider</Button>
          <Button onClick={discover} disabled={discovering}><RefreshCw className={discovering ? "animate-spin" : ""} />Discover</Button>
        </>} />
      <ErrorNote className="mb-4">{providers.error}</ErrorNote>
      <div className="grid gap-4 lg:grid-cols-2">
        {providers.data?.map((p) => (
          <ProviderCard key={p.id} p={p} models={(models.data ?? []).filter((m) => m.provider_id === p.id && m.available)} onChange={reloadAll} />
        ))}
      </div>

      <Card className="mt-6">
        <CardHeader title="Available models" description="Metadata as reported by each runtime." />
        {!models.data?.length ? (
          <Empty icon={<Boxes />} title="No models found">Pull a model with Ollama (<code className="font-mono">ollama pull llama3.2</code>) and refresh.</Empty>
        ) : (
          <Table>
            <thead><tr><th>Model</th><th>Runtime</th><th>Family</th><th>Params</th><th>Quant.</th><th>Context</th><th>Size</th><th>Status</th><th /></tr></thead>
            <tbody>
              {models.data.map((m) => (
                <tr key={m.id} className={m.available ? "" : "opacity-50"}>
                  <td className="font-mono text-xs">{m.name}</td>
                  <td className="text-muted">{m.provider_name}{m.is_cloud && <Badge tone="info" className="ml-1.5">cloud</Badge>}</td>
                  <td className="text-muted">{m.family ?? "—"}</td>
                  <td className="text-muted">{m.parameter_size ?? "—"}</td>
                  <td className="text-muted">{m.quantization ?? "—"}</td>
                  <td className="text-muted tabular-nums">{m.context_length?.toLocaleString() ?? "—"}</td>
                  <td className="text-muted tabular-nums">{formatBytes(m.size_bytes)}</td>
                  <td><StatusBadge status={m.available ? "online" : "offline"} /></td>
                  <td className="text-right">
                    {defaultModel === m.name ? <Badge tone="accent"><Star className="size-3" />default</Badge> : m.available && (
                      <Button size="sm" variant="ghost" onClick={() => setDefault(m)}>Set default</Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Dialog open={adding} onClose={() => setAdding(false)} title="Connect an AI provider">
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-1 rounded-lg border border-line bg-bg p-1">
            {(["cloud", "local"] as const).map((m) => (
              <button key={m} onClick={() => setMode(m)} className={`cursor-pointer rounded-md py-1.5 text-sm ${mode === m ? "bg-panel-2 text-fg" : "text-muted"}`}>
                {m === "cloud" ? "Cloud AI (Claude, GPT, Qwen…)" : "Local / custom endpoint"}
              </button>
            ))}
          </div>
          {mode === "cloud" ? (
            <>
              <Field label="Provider">
                <Select value={presetId} onChange={(e) => setPresetId(e.target.value)}>
                  {presets.data?.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
                </Select>
              </Field>
              <Field label="API key" hint={preset && <>Get one at <a className="text-accent hover:underline" href={preset.key_url} target="_blank" rel="noreferrer">{preset.key_url.replace("https://", "")}</a>. Stored in the macOS Keychain, never in the hub database.</>}>
                <Input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="sk-…" autoComplete="off" />
              </Field>
              <Field label="Display name (optional)"><Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder={preset?.name} /></Field>
              <p className="rounded-md border border-info/30 bg-info/5 px-3 py-2 text-xs text-info">
                Prompts sent to cloud models leave this device and may cost money. Cloud models stay off for file-reading tasks and for API keys unless you allow them.
              </p>
            </>
          ) : (
            <>
              <Field label="Name"><Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="My LM Studio" /></Field>
              <Field label="Type">
                <Select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
                  <option value="openai_compat">OpenAI-compatible (LM Studio, llama.cpp, vLLM, LocalAI…)</option>
                  <option value="ollama">Ollama (e.g. on another computer)</option>
                  <option value="anthropic">Anthropic-compatible</option>
                </Select>
              </Field>
              <Field label="Base URL"><Input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} /></Field>
              <Field label="API key (optional)" hint="Stored in the macOS Keychain."><Input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} autoComplete="off" /></Field>
            </>
          )}
          <ErrorNote>{addErr}</ErrorNote>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setAdding(false)}>Cancel</Button>
            <Button onClick={addProvider} disabled={mode === "cloud" ? !apiKey : !form.name || !form.base_url}>Connect</Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}
