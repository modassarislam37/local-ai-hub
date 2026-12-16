"use client";
import { Bot, Database, KeyRound, Network, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Code, CopyButton, NewKeyBanner, useOrigin } from "@/components/api-key";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Switch, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import {
  del, get, patch, post, type Agent, type ApiKey, type Conversation, type MemoryRecord, type Model,
  type ModelRoute, type SettingsResponse,
} from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";

const TABS = ["Simple (any app)", "curl", "Python", "JavaScript", "Anthropic SDK", "Env vars"] as const;

function ApiData({ api, onChanged }: { api: ApiKey; onChanged: () => void }) {
  const convs = useResource(() => get<Conversation[]>(`/api/api-keys/${api.id}/conversations`), [api.id]);
  const mems = useResource(() => get<MemoryRecord[]>(`/api/api-keys/${api.id}/memory`), [api.id]);
  const [open, setOpen] = useState<Conversation | null>(null);
  const [m, setM] = useState({ title: "", content: "" });
  const [err, setErr] = useState<string | null>(null);
  const run = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); convs.reload(); mems.reload(); onChanged(); } catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="space-y-5">
      <p className="text-xs text-muted">This data belongs to <b>{api.name}</b> only. No other API, and not the hub&apos;s own chats or tasks, can read it. Merge it into the Local Mind to share it.</p>
      <ErrorNote>{err}</ErrorNote>
      <div>
        <div className="mb-2 flex items-center justify-between">
          <h3 className="text-sm font-semibold">Sessions ({convs.data?.length ?? 0})</h3>
          {!!convs.data?.length && <Button size="sm" variant="ghost" onClick={() => run(() => del(`/api/api-keys/${api.id}/conversations`))}><Trash2 />Clear history</Button>}
        </div>
        {!convs.data?.length ? <p className="text-xs text-faint">No conversations yet. Send a request with a <code className="font-mono">session_id</code> (or the OpenAI <code className="font-mono">user</code> field) to group them.</p> : (
          <ul className="max-h-56 divide-y divide-line overflow-y-auto rounded-lg border border-line">
            {convs.data.map((c) => (
              <li key={c.id}>
                <button className="flex w-full cursor-pointer items-center gap-2 px-3 py-2 text-left text-sm hover:bg-panel-2/50"
                  onClick={async () => setOpen(open?.id === c.id ? null : await get<Conversation>(`/api/api-keys/${api.id}/conversations/${c.id}`))}>
                  <code className="font-mono text-xs text-accent">{c.session_key}</code>
                  <span className="text-xs text-faint">{c.message_count} messages · {timeAgo(c.updated_at)}</span>
                </button>
                {open?.id === c.id && (
                  <div className="space-y-2 border-t border-line bg-bg px-3 py-2">
                    {open.messages?.map((msg) => (
                      <div key={msg.id} className="text-xs"><span className={cn("font-medium", msg.role === "user" ? "text-accent" : "text-ok")}>{msg.role}:</span> <span className="whitespace-pre-wrap text-muted">{msg.content}</span></div>
                    ))}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div>
        <h3 className="mb-2 text-sm font-semibold">Memory ({mems.data?.length ?? 0})</h3>
        <ul className="max-h-56 divide-y divide-line overflow-y-auto rounded-lg border border-line">
          {mems.data?.map((r) => (
            <li key={r.id} className="flex items-start gap-2 px-3 py-2 text-xs">
              <Badge>{r.kind}</Badge>
              <div className="min-w-0 flex-1">{r.title && <div className="font-medium">{r.title}</div>}<div className="text-muted">{r.content}</div></div>
              <Button size="icon" variant="ghost" title="Delete" onClick={() => run(() => del(`/api/memory/${r.id}`))}><Trash2 /></Button>
            </li>
          ))}
          {!mems.data?.length && <li className="px-3 py-2 text-xs text-faint">Nothing yet. Apps can add memory with <code className="font-mono">POST /v1/memory</code>, or add knowledge below.</li>}
        </ul>
        <div className="mt-3 grid gap-2">
          <Input placeholder="Title (optional)" value={m.title} onChange={(e) => setM({ ...m, title: e.target.value })} />
          <Textarea rows={2} placeholder="Knowledge only this API should know, e.g. product FAQ, tone, customer facts…" value={m.content} onChange={(e) => setM({ ...m, content: e.target.value })} />
          <div><Button size="sm" disabled={!m.content.trim()} onClick={() => run(async () => { await post(`/api/api-keys/${api.id}/memory`, m); setM({ title: "", content: "" }); })}><Plus />Add to this API</Button></div>
        </div>
      </div>
    </div>
  );
}

export default function MyApisPage() {
  const keys = useResource(() => get<ApiKey[]>("/api/api-keys"), []);
  const models = useResource(() => get<Model[]>("/api/models"), []);
  const agents = useResource(() => get<Agent[]>("/api/agents"), []);
  const routes = useResource(() => get<ModelRoute[]>("/api/routes"), []);
  const settings = useResource(() => get<SettingsResponse>("/api/settings"), []);
  const remote = useResource(() => get<{ enabled: boolean; api_base_urls: string[] }>("/api/remote-access"), []);
  const [connecting, setConnecting] = useState(false);
  const [connectForm, setConnectForm] = useState({ agent_id: "", store_history: true, use_mind: false, allow_cloud: false });
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ name: "", description: "", allAll: true, allowed_models: [] as string[], allow_agents: true, allow_cloud: false, rate: "", budget: "" });
  const [newKey, setNewKey] = useState<ApiKey | null>(null);
  const [viewing, setViewing] = useState<ApiKey | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number]>("Simple (any app)");
  const origin = useOrigin();

  const enabled = settings.data?.values.api_gateway_enabled !== false;
  const baseUrl = `${origin}/v1`;
  const exampleModel = routes.data?.[0]?.name ?? models.data?.find((m) => m.provider_kind !== "test" && !m.is_cloud)?.name ?? models.data?.[0]?.name ?? "qwen2.5:7b";
  const keyText = newKey?.key ?? "lah_your_key_here";

  const run = async (fn: () => Promise<unknown>) => {
    setErr(null); setNote(null);
    try { await fn(); keys.reload(); settings.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const connect = () => run(async () => {
    const k = await post<ApiKey>(`/api/api-keys/connect-agent/${connectForm.agent_id}`, {
      store_history: connectForm.store_history, use_mind: connectForm.use_mind, allow_cloud: connectForm.allow_cloud,
    });
    setNewKey(k); setConnecting(false);
  });
  const create = () => run(async () => {
    const k = await post<ApiKey>("/api/api-keys", {
      name: form.name, description: form.description, allowed_models: form.allAll ? [] : form.allowed_models,
      allow_agents: form.allow_agents, allow_cloud: form.allow_cloud, rate_limit_per_minute: form.rate ? Number(form.rate) : null,
      daily_token_limit: form.budget ? Number(form.budget) : null,
    });
    setNewKey(k); setCreating(false); setForm({ ...form, name: "", description: "" });
  });
  const merge = (k: ApiKey) => run(async () => {
    const r = await post<{ results: { memories_added: number; examples_added: number }[] }>("/api/mind/merge", { api_key_ids: [k.id] });
    setNote(`Merged ${k.name} into the Local Mind: ${r.results[0].memories_added} memories, ${r.results[0].examples_added} conversation examples. ${k.name} keeps its own copy.`);
  });

  const examples: Record<(typeof TABS)[number], string> = {
    "Simple (any app)": `# One endpoint, text in → text out. Works from Zapier, n8n, webhooks, Shortcuts, any language.
# "session_id" is optional: with it, the API remembers that conversation.
curl ${baseUrl}/respond \\
  -H "Authorization: Bearer ${keyText}" \\
  -H "Content-Type: application/json" \\
  -d '{"input": "Hello!", "session_id": "customer-42"}'

# → {"output": "...", "session_id": "customer-42", ...}
# This API's own data:  GET/POST /v1/memory   GET /v1/sessions   GET/DELETE /v1/sessions/{id}`,
    curl: `curl ${baseUrl}/chat/completions \\
  -H "Authorization: Bearer ${keyText}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "${exampleModel}", "messages": [{"role": "user", "content": "Hello!"}], "user": "customer-42"}'`,
    Python: `# pip install openai
from openai import OpenAI

client = OpenAI(base_url="${baseUrl}", api_key="${keyText}")
reply = client.chat.completions.create(
    model="${exampleModel}",   # ignored by agent APIs: they always answer as their agent
    messages=[{"role": "user", "content": "Hello!"}],
    user="customer-42",        # optional: the API remembers this session
)
print(reply.choices[0].message.content)`,
    JavaScript: `// npm install openai
import OpenAI from "openai";

const client = new OpenAI({ baseURL: "${baseUrl}", apiKey: "${keyText}" });
const reply = await client.chat.completions.create({
  model: "${exampleModel}",
  messages: [{ role: "user", content: "Hello!" }],
});
console.log(reply.choices[0].message.content);`,
    "Anthropic SDK": `# pip install anthropic  (text messages; streaming supported)
import anthropic

client = anthropic.Anthropic(base_url="${origin}", api_key="${keyText}")
msg = client.messages.create(
    model="${exampleModel}", max_tokens=512,
    messages=[{"role": "user", "content": "Hello!"}],
)
print(msg.content[0].text)`,
    "Env vars": `# Most AI tools and SDKs read these variables (add to ~/.zshrc):
export OPENAI_BASE_URL="${baseUrl}"
export OPENAI_API_KEY="${keyText}"
export ANTHROPIC_BASE_URL="${origin}"
export ANTHROPIC_API_KEY="${keyText}"`,
  };

  return (
    <>
      <PageHeader title="My APIs"
        description="Turn any agent into its own API in one click. Each API has its own key, its own conversations and its own memory: data never mixes between APIs."
        actions={<div className="flex gap-2">
          <Button variant="secondary" onClick={() => setCreating(true)}><KeyRound />Custom API</Button>
          <Button onClick={() => { setConnectForm({ ...connectForm, agent_id: String(agents.data?.[0]?.id ?? "") }); setConnecting(true); }}><Bot />Connect an agent</Button>
        </div>} />
      <ErrorNote className="mb-4">{err ?? keys.error}</ErrorNote>
      {note && <p className="mb-4 rounded-lg border border-ok/30 bg-ok/5 px-4 py-2 text-sm text-ok">{note}</p>}
      {newKey && <NewKeyBanner api={newKey} onDone={() => setNewKey(null)} />}

      {!keys.data?.length ? (
        <Card className="mb-6"><Empty icon={<KeyRound />} title="No APIs yet">Click <b>Connect an agent</b>: you get an API key that answers as that agent, ready to plug into any app.</Empty></Card>
      ) : (
        <div className="mb-6 grid gap-4 lg:grid-cols-2 2xl:grid-cols-3">
          {keys.data.map((k) => (
            <Card key={k.id} className={cn(!k.enabled && "opacity-60")}>
              <div className="flex items-start gap-3 p-5">
                <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-accent/15 text-accent">{k.agent_id ? <Bot className="size-4.5" /> : <KeyRound className="size-4.5" />}</div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2"><h3 className="truncate font-semibold">{k.name}</h3><code className="font-mono text-[11px] text-faint">{k.prefix}…</code></div>
                  <p className="mt-0.5 text-xs text-muted">{k.agent_id ? (k.agent_name ? <>Answers as <b>{k.agent_name}</b></> : <span className="text-warn">Its agent was deleted</span>) : "Model access key"}</p>
                </div>
                <Switch checked={k.enabled} onChange={(v) => run(() => patch(`/api/api-keys/${k.id}`, { enabled: v }))} label={`Enable ${k.name}`} />
              </div>
              <div className="space-y-2 border-t border-line px-5 py-3 text-xs">
                <div className="flex flex-wrap gap-1">
                  {!k.agent_id && (k.allowed_models.length ? k.allowed_models.map((m) => <Badge key={m}>{m}</Badge>) : <Badge tone="info">all models</Badge>)}
                  {k.allow_cloud ? <Badge tone="info">cloud allowed</Badge> : <Badge tone="ok">local only</Badge>}
                  {k.rate_limit_per_minute && <Badge tone="warn">{k.rate_limit_per_minute}/min</Badge>}
                  {k.daily_token_limit && <Badge tone={(k.tokens_today ?? 0) >= k.daily_token_limit ? "bad" : "info"}>
                    {(k.tokens_today ?? 0).toLocaleString()} / {k.daily_token_limit.toLocaleString()} tokens today</Badge>}
                </div>
                <div className="flex justify-between"><span className="text-faint">Isolated data</span><span>{k.conversation_count} sessions · {k.memory_count} memories</span></div>
                <label className="flex items-center justify-between"><span className="text-faint">Remember conversations</span><Switch checked={k.store_history} onChange={(v) => run(() => patch(`/api/api-keys/${k.id}`, { store_history: v }))} label="Remember conversations" /></label>
                <label className="flex items-center justify-between"><span className="text-faint">Read the Local Mind</span><Switch checked={k.use_mind} onChange={(v) => run(() => patch(`/api/api-keys/${k.id}`, { use_mind: v }))} label="Read the Local Mind" /></label>
                <div className="text-[11px] text-faint">{k.request_count} requests · {(k.prompt_tokens + k.completion_tokens).toLocaleString()} tokens · last used {timeAgo(k.last_used_at)}</div>
              </div>
              <div className="flex gap-2 border-t border-line px-5 py-3">
                <Button size="sm" variant="secondary" onClick={() => setViewing(k)}><Database />Data</Button>
                <Button size="sm" variant="ghost" onClick={() => merge(k)} title="Copy this API's data into the shared Local Mind"><Network />Merge into Mind</Button>
                <Button size="sm" variant="ghost" className="ml-auto" title="Revoke API and delete its data"
                  onClick={() => { if (confirm(`Revoke "${k.name}"? Its key stops working and its ${k.conversation_count} sessions and ${k.memory_count} memories are deleted. Merge it into the Mind first to keep them.`)) run(() => del(`/api/api-keys/${k.id}`)); }}><Trash2 /></Button>
              </div>
            </Card>
          ))}
        </div>
      )}

      <Card>
        <CardHeader title="Connect your app" description="Every API speaks the OpenAI and Anthropic formats, plus a one-line /v1/respond endpoint."
          actions={<label className="flex items-center gap-2 text-xs text-muted">Gateway {enabled ? "on" : "off"}
            <Switch checked={enabled} onChange={(v) => run(() => patch("/api/settings", { values: { api_gateway_enabled: v } }))} label="Gateway enabled" /></label>} />
        <CardBody className="space-y-4">
          <div className="flex items-center gap-2"><span className="w-28 text-xs text-faint">This computer</span><code className="flex-1 truncate rounded-md border border-line bg-bg px-3 py-1.5 font-mono text-xs">{baseUrl}</code><CopyButton text={baseUrl} /></div>
          {remote.data?.api_base_urls.map((u) => (
            <div key={u} className="flex items-center gap-2"><span className="w-28 text-xs text-ok">Your devices</span><code className="flex-1 truncate rounded-md border border-ok/30 bg-ok/5 px-3 py-1.5 font-mono text-xs">{u}</code><CopyButton text={u} /></div>
          ))}
          <div className="flex flex-wrap gap-1 border-b border-line">
            {TABS.map((t) => (
              <button key={t} onClick={() => setTab(t)} className={cn("-mb-px cursor-pointer border-b-2 px-3 py-1.5 text-sm", tab === t ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg")}>{t}</button>
            ))}
          </div>
          <Code>{examples[tab]}</Code>
          <p className="text-xs text-muted">{remote.data?.enabled
            ? "Your other devices reach the hub over Tailscale. Only devices signed in to your Tailscale account can connect, and the API key is still required."
            : <>Only this computer can reach the hub. To use your APIs from your phone or other computers, run <code className="font-mono">./scripts/remote-access.sh on</code> (needs Tailscale).</>}</p>
        </CardBody>
      </Card>

      <Dialog open={connecting} onClose={() => setConnecting(false)} title="Connect an agent → new API">
        <div className="space-y-4">
          <Field label="Agent" hint="Every request to this API is answered by this agent, with its instructions and knowledge.">
            <Select value={connectForm.agent_id} onChange={(e) => setConnectForm({ ...connectForm, agent_id: e.target.value })}>
              {agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </Select>
          </Field>
          <Checkbox checked={connectForm.store_history} onChange={(v) => setConnectForm({ ...connectForm, store_history: v })}>Remember conversations (per session, private to this API)</Checkbox>
          <Checkbox checked={connectForm.use_mind} onChange={(v) => setConnectForm({ ...connectForm, use_mind: v })}>Let this API read the Local Mind (read-only)</Checkbox>
          <Checkbox checked={connectForm.allow_cloud} onChange={(v) => setConnectForm({ ...connectForm, allow_cloud: v })}>Allow a cloud model if the agent uses one (costs credits; data leaves this device)</Checkbox>
          <div className="flex justify-end gap-2 border-t border-line pt-4">
            <Button variant="secondary" onClick={() => setConnecting(false)}>Cancel</Button>
            <Button onClick={connect} disabled={!connectForm.agent_id}><Bot />Create API</Button>
          </div>
        </div>
      </Dialog>

      <Dialog open={creating} onClose={() => setCreating(false)} title="Custom API (model access)">
        <div className="space-y-4">
          <Field label="Name" hint="Which app or script will use this API?">
            <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="My Python script" />
          </Field>
          <Field label="Description (optional)"><Input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
          <div>
            <div className="mb-2 text-xs font-medium text-muted">Models</div>
            <Checkbox checked={form.allAll} onChange={(v) => setForm({ ...form, allAll: v })}>All local models</Checkbox>
            {!form.allAll && (
              <div className="mt-2 max-h-48 space-y-1.5 overflow-y-auto rounded-lg border border-line p-3">
                {models.data?.map((m) => (
                  <Checkbox key={m.id} checked={form.allowed_models.includes(m.name)}
                    onChange={(v) => setForm({ ...form, allowed_models: v ? [...form.allowed_models, m.name] : form.allowed_models.filter((x) => x !== m.name) })}>
                    <span className="font-mono text-xs">{m.name}</span>
                  </Checkbox>
                ))}
              </div>
            )}
          </div>
          <Checkbox checked={form.allow_agents} onChange={(v) => setForm({ ...form, allow_agents: v })}>Allow agents (<code className="font-mono text-xs">agent:&lt;name&gt;</code>)</Checkbox>
          <Checkbox checked={form.allow_cloud} onChange={(v) => setForm({ ...form, allow_cloud: v })}>Allow cloud models (Claude, GPT…): these use your provider credits and send data off-device</Checkbox>
          <Field label="Rate limit (requests per minute, optional)">
            <Input type="number" min={1} value={form.rate} onChange={(e) => setForm({ ...form, rate: e.target.value })} placeholder="unlimited" />
          </Field>
          <Field label="Daily token budget (optional)" hint="Requests are refused once today's tokens reach this; resets 00:00 UTC.">
            <Input type="number" min={1} value={form.budget} onChange={(e) => setForm({ ...form, budget: e.target.value })} placeholder="unlimited" />
          </Field>
          <div className="flex justify-end gap-2 border-t border-line pt-4">
            <Button variant="secondary" onClick={() => setCreating(false)}>Cancel</Button>
            <Button onClick={create} disabled={!form.name.trim() || (!form.allAll && !form.allowed_models.length)}><KeyRound />Create API</Button>
          </div>
        </div>
      </Dialog>

      <Dialog open={!!viewing} onClose={() => setViewing(null)} title={viewing ? `${viewing.name}: private data` : ""} wide>
        {viewing && <ApiData api={viewing} onChanged={keys.reload} />}
      </Dialog>
    </>
  );
}
