"use client";
import { Cloud, Globe, Loader2, Plug, RefreshCw, Server, Zap } from "lucide-react";
import { useState } from "react";
import { NewKeyBanner } from "@/components/api-key";
import { runCommand } from "@/components/command-center";
import { SubscriptionsCard } from "@/components/subscriptions-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/form";
import { PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, post, type ApiKey, type Model, type Preset, type Provider } from "@/lib/api";

function Note({ n }: { n: { ok: boolean; text: string } | null }) {
  if (!n) return null;
  return <p className={`rounded-md border px-3 py-2 text-sm ${n.ok ? "border-ok/30 bg-ok/5 text-ok" : "border-bad/30 bg-bad/5 text-bad"}`}>{n.text}</p>;
}

/** Cloud AI with an API key: the key goes straight to the macOS Keychain. */
function CloudCard({ onDone }: { onDone: () => void }) {
  const presets = useResource(() => get<Preset[]>("/api/providers/presets"), []);
  const [id, setId] = useState("gemini");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const preset = presets.data?.find((p) => p.id === id) ?? presets.data?.[0];
  const connect = async () => {
    if (!preset) return;
    setBusy(true); setNote(null);
    try {
      const p = await post<Provider>("/api/providers", { name: preset.name, kind: preset.kind, base_url: preset.base_url, api_key: key });
      setKey(""); onDone();
      setNote({ ok: p.status === "online", text: p.status === "online" ? `${p.name} connected: ${p.model_count} models. Turn one into an agent API below.` : `${p.name} added but not reachable: ${p.last_error ?? p.status}` });
    } catch (e) { setNote({ ok: false, text: (e as Error).message }); } finally { setBusy(false); }
  };
  return (
    <Card>
      <CardHeader title={<span className="flex items-center gap-2"><Cloud className="size-4 text-accent" />Cloud AI with an API key</span>}
        description="OpenAI, Anthropic, Gemini, Groq, OpenRouter, Mistral, DeepSeek… Several have free tiers." />
      <CardBody className="space-y-3">
        <div className="grid gap-3 md:grid-cols-[12rem_1fr_auto] md:items-end">
          <Field label="Service"><Select value={preset?.id} onChange={(e) => setId(e.target.value)}>
            {presets.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Select></Field>
          <Field label="API key" hint={preset ? <>Get one at <a className="text-accent hover:underline" href={preset.key_url} target="_blank" rel="noreferrer">{new URL(preset.key_url).host}</a>. Stored in your Keychain.</> : undefined}>
            <Input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="paste the key" /></Field>
          <Button disabled={!key || busy} onClick={connect}>{busy ? <Loader2 className="animate-spin" /> : <Plug />}Connect</Button>
        </div>
        <Note n={note} />
      </CardBody>
    </Card>
  );
}

/** Any OpenAI-compatible server (LM Studio, vLLM, llama.cpp, a friend's hub, a company gateway…). */
function EndpointCard({ onDone }: { onDone: () => void }) {
  const [f, setF] = useState({ name: "", base_url: "", api_key: "" });
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const add = async () => {
    setBusy(true); setNote(null);
    try {
      const p = await post<Provider>("/api/providers", { name: f.name, kind: "openai_compat", base_url: f.base_url, ...(f.api_key ? { api_key: f.api_key } : {}) });
      setF({ name: "", base_url: "", api_key: "" }); onDone();
      setNote({ ok: p.status === "online", text: p.status === "online" ? `${p.name}: ${p.model_count} models found.` : `${p.name} added but not reachable: ${p.last_error ?? p.status}` });
    } catch (e) { setNote({ ok: false, text: (e as Error).message }); } finally { setBusy(false); }
  };
  return (
    <Card>
      <CardHeader title={<span className="flex items-center gap-2"><Globe className="size-4 text-accent" />Any OpenAI-compatible endpoint</span>}
        description="LM Studio, vLLM, llama.cpp server, LocalAI, Jan, another hub, or any service that speaks the OpenAI API." />
      <CardBody className="space-y-3">
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="LM Studio" /></Field>
          <Field label="Base URL" hint="usually ends in /v1"><Input value={f.base_url} onChange={(e) => setF({ ...f, base_url: e.target.value })} placeholder="http://127.0.0.1:1234/v1" /></Field>
          <Field label="API key (optional)"><Input type="password" autoComplete="off" value={f.api_key} onChange={(e) => setF({ ...f, api_key: e.target.value })} /></Field>
        </div>
        <Button size="sm" disabled={!f.name || !f.base_url || busy} onClick={add}>{busy ? <Loader2 className="animate-spin" /> : <Plug />}Add endpoint</Button>
        <Note n={note} />
      </CardBody>
    </Card>
  );
}

function LocalCard({ providers, onRescan }: { providers: Provider[]; onRescan: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const local = providers.filter((p) => !p.is_cloud);
  return (
    <Card>
      <CardHeader title={<span className="flex items-center gap-2"><Server className="size-4 text-accent" />Local runtimes</span>}
        description="Found automatically: Ollama, LM Studio, llama.cpp, vLLM, LocalAI… Free and private."
        actions={<Button size="sm" variant="secondary" disabled={busy} onClick={async () => { setBusy(true); try { await onRescan(); } finally { setBusy(false); } }}>
          {busy ? <Loader2 className="animate-spin" /> : <RefreshCw />}Rescan</Button>} />
      <ul className="divide-y divide-line">
        {local.map((p) => (
          <li key={p.id} className="flex items-center gap-3 px-5 py-2.5 text-sm">
            <span className="font-medium">{p.name}</span><code className="text-xs text-faint">{p.base_url}</code>
            <span className="ml-auto text-xs text-faint">{p.model_count} models</span>
            <Badge tone={p.status === "online" ? "ok" : "bad"}>{p.status}</Badge>
          </li>
        ))}
        {!local.length && <li className="px-5 py-3 text-sm text-muted">None running. Install Ollama (ollama.com) and pull a model, then Rescan.</li>}
      </ul>
    </Card>
  );
}

/** Pick any connected model and get an agent + API for it in one click. */
function ModelToApiCard({ models, version }: { models: Model[]; version: number }) {
  const [model, setModel] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [fresh, setFresh] = useState<ApiKey | null>(null);
  const usable = models.filter((m) => m.available && m.provider_kind !== "test");
  const create = async () => {
    const m = usable.find((x) => x.name === model);
    if (!m) return;
    setBusy(true); setNote(null);
    try {
      const r = await runCommand("agent.create", { name: name.trim() || `${m.name} agent`, model: m.name, create_api: true });
      if (r.ok && r.key) {
        const keys = await get<ApiKey[]>("/api/api-keys");
        const k = keys.find((x) => r.key?.startsWith(x.prefix));
        if (k) setFresh({ ...k, key: r.key });
      }
      setNote({ ok: r.ok, text: r.message }); setName("");
    } catch (e) { setNote({ ok: false, text: (e as Error).message }); } finally { setBusy(false); }
  };
  return (
    <Card key={version}>
      <CardHeader title={<span className="flex items-center gap-2"><Zap className="size-4 text-accent" />Turn any model into an agent API</span>}
        description="Choose a model from anything connected above; you get an agent and its own private API." />
      <CardBody className="space-y-3">
        {fresh && <NewKeyBanner api={fresh} onDone={() => setFresh(null)} />}
        <div className="grid gap-3 md:grid-cols-[1fr_1fr_auto] md:items-end">
          <Field label="Model"><Select value={model} onChange={(e) => setModel(e.target.value)}>
            <option value="">Choose…</option>
            {usable.map((m) => <option key={m.id} value={m.name}>{m.name} · {m.provider_name}{m.is_cloud ? " (cloud)" : ""}</option>)}
          </Select></Field>
          <Field label="Agent name"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder={model ? `${model} agent` : "My agent"} /></Field>
          <Button disabled={!model || busy} onClick={create}>{busy ? <Loader2 className="animate-spin" /> : <Zap />}Create agent + API</Button>
        </div>
        <Note n={note} />
      </CardBody>
    </Card>
  );
}

export default function ConnectionsPage() {
  const providers = useResource(() => get<Provider[]>("/api/providers"), [], ["provider."]);
  const models = useResource(() => get<Model[]>("/api/models"), [], ["provider."]);
  const [version, setVersion] = useState(0);
  const refresh = () => { providers.reload(); models.reload(); setVersion((v) => v + 1); };
  return (
    <>
      <PageHeader title="Connections" description="Connect every kind of AI agent and model, and get an API for each one." />
      <SubscriptionsCard full onChanged={refresh} />
      <div className="mb-6 grid gap-6 xl:grid-cols-2">
        <CloudCard onDone={refresh} />
        <EndpointCard onDone={refresh} />
      </div>
      <div className="mb-6"><LocalCard providers={providers.data ?? []} onRescan={async () => { await post("/api/providers/discover", {}); refresh(); }} /></div>
      <ModelToApiCard models={models.data ?? []} version={version} />
    </>
  );
}
