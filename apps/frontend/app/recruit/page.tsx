"use client";
import { Briefcase, Eye, Loader2, MessageSquare, Plus, RotateCcw, Send, Sparkles, Trash2, UserCheck, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { NewKeyBanner } from "@/components/api-key";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Switch, Textarea } from "@/components/ui/form";
import { PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { get, post, put, type Agent, type ApiKey, type Model, type ModelRoute, type Persona, type ToolDef } from "@/lib/api";
import { cn } from "@/lib/utils";

type Template = { id: string; summary: string; persona: Partial<Persona> };
type TraitDef = { id: string; low: string; high: string };
type Msg = { role: "user" | "assistant"; content: string };

const EMPTY: Persona = {
  name: "", avatar: "🤖", role: "", tagline: "", backstory: "", traits: {}, tone_words: [], speaking_style: "",
  language: "", expertise: [], goals: "", do: [], dont: [], greeting: "", catchphrases: [], examples: [],
  extra_instructions: "",
};
const AVATARS = ["🤖", "🌞", "🎓", "🧑‍💻", "✍️", "📊", "🚀", "🌿", "🦊", "🐼", "🦉", "🧙", "👩‍⚕️", "🧑‍🍳", "🎨", "⚖️"];
const withDefaults = (p: Partial<Persona>): Persona => ({ ...EMPTY, ...p, traits: { ...(p.traits ?? {}) } });

/** A textarea bound to a list of strings, one per line. */
function Lines({ value, onChange, placeholder, rows = 3 }: { value: string[]; onChange: (v: string[]) => void; placeholder?: string; rows?: number }) {
  const [text, setText] = useState(value.join("\n"));
  const last = useRef(value);
  useEffect(() => { if (value !== last.current) { setText(value.join("\n")); last.current = value; } }, [value]);
  return (
    <Textarea rows={rows} value={text} placeholder={placeholder} onChange={(e) => {
      setText(e.target.value);
      const v = e.target.value.split("\n").map((x) => x.trim()).filter(Boolean);
      last.current = v; onChange(v);
    }} />
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="space-y-3 border-t border-line pt-4 first:border-0 first:pt-0"><h4 className="text-xs font-semibold uppercase tracking-wide text-faint">{title}</h4>{children}</div>;
}

function TraitSlider({ t, value, onChange }: { t: TraitDef; value: number | undefined; onChange: (v: number | undefined) => void }) {
  const v = value ?? 50;
  return (
    <div className="grid grid-cols-[6.5rem_1fr_6.5rem] items-center gap-2 text-xs">
      <span className={cn("text-right", v < 40 ? "font-medium text-fg" : "text-faint")}>{t.low}</span>
      <input type="range" min={0} max={100} step={5} value={v} aria-label={`${t.low} to ${t.high}`}
        onChange={(e) => { const n = Number(e.target.value); onChange(n === 50 ? undefined : n); }}
        className="w-full accent-[var(--color-accent,#7c6cf0)]" />
      <span className={cn(v > 60 ? "font-medium text-fg" : "text-faint")}>{t.high}</span>
    </div>
  );
}

export default function RecruitPage() {
  const data = useResource(() => get<{ templates: Template[]; traits: TraitDef[] }>("/api/recruit/templates"), []);
  const team = useResource(() => get<Agent[]>("/api/agents"), [], ["agent."]);
  const models = useResource(() => get<Model[]>("/api/models"), []);
  const routes = useResource(() => get<ModelRoute[]>("/api/routes"), []);
  const tools = useResource(() => get<ToolDef[]>("/api/tools"), []);

  const [p, setP] = useState<Persona>(withDefaults({ name: "", avatar: "🤖" }));
  const [editing, setEditing] = useState<Agent | null>(null);
  const [brain, setBrain] = useState("");  // JSON {model_name, provider_id} or ""
  const [agentTools, setAgentTools] = useState<string[]>([]);
  const [memory, setMemory] = useState(true);
  const [createApi, setCreateApi] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [fresh, setFresh] = useState<ApiKey | null>(null);
  const [prompt, setPrompt] = useState<string | null>(null);
  const [showPrompt, setShowPrompt] = useState(false);
  const [chat, setChat] = useState<Msg[]>([]);
  const [draft, setDraft] = useState("");
  const [thinking, setThinking] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);

  const set = <K extends keyof Persona>(k: K, v: Persona[K]) => setP((x) => ({ ...x, [k]: v }));
  const brainBody = useMemo(() => (brain ? JSON.parse(brain) as { model_name: string; provider_id: number | null } : {}), [brain]);

  const startChat = (persona: Persona) => { setChat(persona.greeting ? [{ role: "assistant", content: persona.greeting }] : []); setChatError(null); };
  const load = (persona: Partial<Persona>, agent: Agent | null = null) => {
    const full = withDefaults(persona);
    setP(full); setEditing(agent); setError(null); setNotice(null); startChat(full);
    setBrain(agent?.model_name ? JSON.stringify({ model_name: agent.model_name, provider_id: agent.provider_id }) : "");
    setAgentTools(agent?.tools ?? []); setMemory(agent?.memory_enabled ?? true);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  // first visit: start with the first template
  useEffect(() => { if (data.data && !p.name && !editing) load(data.data.templates[0].persona); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [data.data]);

  // live compiled prompt
  useEffect(() => {
    if (!showPrompt || !p.name) return;
    const t = setTimeout(() => post<{ system_prompt: string }>("/api/recruit/preview", p).then((r) => setPrompt(r.system_prompt)).catch(() => {}), 300);
    return () => clearTimeout(t);
  }, [p, showPrompt]);

  const send = async () => {
    const text = draft.trim();
    if (!text || !p.name) return;
    const next: Msg[] = [...chat, { role: "user", content: text }];
    setChat(next); setDraft(""); setThinking(true); setChatError(null);
    try {
      const r = await post<{ reply: string }>("/api/recruit/interview", { persona: p, ...brainBody, messages: next });
      setChat([...next, { role: "assistant", content: r.reply }]);
    } catch (e) { setChatError((e as Error).message); } finally { setThinking(false); }
  };

  const hire = async () => {
    setBusy(true); setError(null); setNotice(null);
    const body = { persona: p, ...brainBody, tools: agentTools, memory_enabled: memory };
    try {
      if (editing) {
        const r = await put<{ agent: Agent }>(`/api/recruit/agents/${editing.id}`, body);
        setEditing(r.agent); setNotice(`${p.name} has been retrained. Their APIs now use the new personality.`);
      } else {
        const r = await post<{ agent: Agent; api?: ApiKey; key?: string }>("/api/recruit/hire", { ...body, create_api: createApi });
        setEditing(r.agent);
        if (r.api && r.key) setFresh({ ...r.api, key: r.key });
        setNotice(`${p.name} joined your team!`);
      }
      team.reload();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };

  const fromAgent = (a: Agent): Partial<Persona> => a.persona ?? {
    name: a.name, role: a.role, tagline: a.description, extra_instructions: a.system_prompt, avatar: "🤖",
  };
  const usableModels = (models.data ?? []).filter((m) => m.available && m.provider_kind !== "test");

  return (
    <>
      <PageHeader title="Recruitment room" description="Design agents with their own personality, interview them, then hire them onto your team." />

      <Card className="mb-6">
        <CardHeader title="Candidates" description="Start from a profile, then make it your own." />
        <div className="flex gap-3 overflow-x-auto p-5">
          {data.data?.templates.map((t) => (
            <button key={t.id} onClick={() => load(t.persona)}
              className="w-44 shrink-0 cursor-pointer rounded-lg border border-line p-3 text-left transition-colors hover:border-accent">
              <div className="text-2xl">{t.persona.avatar}</div>
              <div className="mt-1 text-sm font-medium">{t.id === "blank" ? "Blank profile" : t.persona.name}</div>
              <div className="text-[11px] text-faint">{t.summary}</div>
            </button>
          ))}
        </div>
      </Card>

      {!!team.data?.length && (
        <Card className="mb-6">
          <CardHeader title="Your team" description="Click someone to retrain their personality." />
          <div className="flex flex-wrap gap-2 p-5">
            {team.data.map((a) => (
              <button key={a.id} onClick={() => load(fromAgent(a), a)}
                className={cn("flex cursor-pointer items-center gap-2 rounded-full border px-3 py-1.5 text-sm hover:border-accent",
                  editing?.id === a.id ? "border-accent bg-accent/10" : "border-line")}>
                <span>{a.persona?.avatar ?? "🤖"}</span>{a.name}
                {!a.persona && <span className="text-[10px] text-faint">no profile</span>}
              </button>
            ))}
          </div>
        </Card>
      )}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_26rem]">
        <Card>
          <CardHeader title={editing ? `Retraining ${editing.name}` : "Profile"}
            actions={editing ? <Button size="sm" variant="ghost" onClick={() => load(EMPTY)}><Plus />New recruit</Button> : undefined} />
          <CardBody className="space-y-5">
            <Section title="Identity">
              <div className="flex flex-wrap gap-1.5">
                {AVATARS.map((a) => (
                  <button key={a} onClick={() => set("avatar", a)} aria-label={`Avatar ${a}`}
                    className={cn("grid size-9 cursor-pointer place-items-center rounded-md border text-lg", p.avatar === a ? "border-accent bg-accent/10" : "border-line hover:border-line-strong")}>{a}</button>
                ))}
                <Input className="w-16 text-center text-lg" value={p.avatar} maxLength={8} onChange={(e) => set("avatar", e.target.value)} aria-label="Custom avatar emoji" />
              </div>
              <div className="grid gap-3 md:grid-cols-2">
                <Field label="Name"><Input value={p.name} onChange={(e) => set("name", e.target.value)} placeholder="Sunny" /></Field>
                <Field label="Job title"><Input value={p.role} onChange={(e) => set("role", e.target.value)} placeholder="Customer support specialist" /></Field>
              </div>
              <Field label="Tagline"><Input value={p.tagline} onChange={(e) => set("tagline", e.target.value)} placeholder="One line that sums them up" /></Field>
              <Field label="Backstory" hint="Who they are, their experience, what they care about.">
                <Textarea rows={3} value={p.backstory} onChange={(e) => set("backstory", e.target.value)} /></Field>
            </Section>

            <Section title="Personality">
              <div className="space-y-2.5">
                {data.data?.traits.map((t) => (
                  <TraitSlider key={t.id} t={t} value={p.traits[t.id]} onChange={(v) => {
                    const traits = { ...p.traits };
                    if (v === undefined) delete traits[t.id]; else traits[t.id] = v;
                    set("traits", traits);
                  }} />
                ))}
              </div>
              <p className="text-[11px] text-faint">The middle means "no preference". Inventive also makes answers more varied.</p>
              <Field label="Tone words" hint="Comma-separated, e.g. friendly, patient, witty">
                <Input value={p.tone_words.join(", ")} onChange={(e) => set("tone_words", e.target.value.split(",").map((x) => x.trim()).filter(Boolean))} /></Field>
            </Section>

            <Section title="Voice">
              <Field label="Speaking style" hint="How they structure and phrase answers.">
                <Textarea rows={2} value={p.speaking_style} onChange={(e) => set("speaking_style", e.target.value)} placeholder="Short paragraphs, plain words, one clear next step at the end." /></Field>
              <div className="grid gap-3 md:grid-cols-2">
                <Field label="Language" hint="Empty = reply in the user's language"><Input value={p.language} onChange={(e) => set("language", e.target.value)} placeholder="e.g. Bangla, English" /></Field>
                <Field label="Greeting"><Input value={p.greeting} onChange={(e) => set("greeting", e.target.value)} placeholder="Hi! How can I help?" /></Field>
              </div>
              <Field label="Catchphrases" hint="One per line; used now and then"><Lines value={p.catchphrases} onChange={(v) => set("catchphrases", v)} rows={2} /></Field>
            </Section>

            <Section title="Skills and goals">
              <Field label="Expertise" hint="One per line"><Lines value={p.expertise} onChange={(v) => set("expertise", v)} /></Field>
              <Field label="Goals"><Textarea rows={2} value={p.goals} onChange={(e) => set("goals", e.target.value)} placeholder="What should every conversation achieve?" /></Field>
            </Section>

            <Section title="Rules">
              <div className="grid gap-3 md:grid-cols-2">
                <Field label="Always" hint="One per line"><Lines value={p.do} onChange={(v) => set("do", v)} /></Field>
                <Field label="Never" hint="One per line"><Lines value={p.dont} onChange={(v) => set("dont", v)} /></Field>
              </div>
            </Section>

            <Section title="Example conversations">
              {p.examples.map((ex, i) => (
                <div key={i} className="grid gap-2 rounded-md border border-line p-3 md:grid-cols-[1fr_1fr_auto]">
                  <Input value={ex.user} placeholder="User says…" onChange={(e) => set("examples", p.examples.map((x, j) => j === i ? { ...x, user: e.target.value } : x))} />
                  <Input value={ex.agent} placeholder={`${p.name || "Agent"} replies…`} onChange={(e) => set("examples", p.examples.map((x, j) => j === i ? { ...x, agent: e.target.value } : x))} />
                  <Button size="icon" variant="ghost" onClick={() => set("examples", p.examples.filter((_, j) => j !== i))} aria-label="Remove example"><Trash2 /></Button>
                </div>
              ))}
              {p.examples.length < 8 && <Button size="sm" variant="secondary" onClick={() => set("examples", [...p.examples, { user: "", agent: "" }])}><Plus />Add example</Button>}
            </Section>

            <Section title="Brain and abilities">
              <Field label="Brain (model)" hint="Any connected model, orchestrator route or personal agent (e.g. your Claude subscription).">
                <Select value={brain} onChange={(e) => setBrain(e.target.value)}>
                  <option value="">Hub default model</option>
                  {(routes.data ?? []).filter((r) => r.enabled).map((r) => (
                    <option key={`r${r.id}`} value={JSON.stringify({ model_name: r.name, provider_id: null })}>Route: {r.name}</option>
                  ))}
                  {usableModels.map((m) => (
                    <option key={m.id} value={JSON.stringify({ model_name: m.name, provider_id: m.provider_id })}>{m.name} · {m.provider_name}{m.is_cloud ? " (cloud)" : ""}</option>
                  ))}
                </Select>
              </Field>
              <Field label="Tools for tasks" hint="Leave empty for a chat-only personality. Tools ask for approval as usual.">
                <div className="flex flex-wrap gap-x-4 gap-y-1.5">
                  {tools.data?.filter((t) => t.enabled).map((t) => (
                    <Checkbox key={t.name} checked={agentTools.includes(t.name)} onChange={(v) => setAgentTools(v ? [...agentTools, t.name] : agentTools.filter((x) => x !== t.name))}>
                      <span className="font-mono text-xs">{t.name}</span>{t.risk_level === "high" && <Badge tone="warn" className="ml-1">high risk</Badge>}
                    </Checkbox>
                  ))}
                </div>
              </Field>
              <label className="flex items-center gap-2 text-sm"><Switch checked={memory} onChange={setMemory} label="Long-term memory" />Long-term memory</label>
              <Field label="Extra instructions" hint="Anything else, in your own words.">
                <Textarea rows={3} value={p.extra_instructions} onChange={(e) => set("extra_instructions", e.target.value)} /></Field>
            </Section>

            <div className="border-t border-line pt-4">
              <Button size="sm" variant="ghost" onClick={() => setShowPrompt(!showPrompt)}><Eye />{showPrompt ? "Hide" : "Show"} the instructions this creates</Button>
              {showPrompt && <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded-md border border-line bg-bg p-3 font-mono text-[11px] text-muted">{prompt ?? "…"}</pre>}
            </div>
          </CardBody>
        </Card>

        <div className="space-y-6 xl:sticky xl:top-6 xl:self-start">
          <Card>
            <CardBody className="space-y-3">
              <div className="flex items-center gap-3">
                <div className="grid size-14 place-items-center rounded-xl bg-accent/10 text-3xl">{p.avatar || "🤖"}</div>
                <div className="min-w-0">
                  <div className="truncate text-lg font-semibold">{p.name || "Unnamed"}</div>
                  <div className="truncate text-sm text-muted">{p.role || "No title yet"}</div>
                </div>
              </div>
              {p.tagline && <p className="text-sm italic text-muted">“{p.tagline}”</p>}
              <div className="flex flex-wrap gap-1">
                {data.data?.traits.filter((t) => { const v = p.traits[t.id]; return v !== undefined && (v < 40 || v > 60); }).map((t) => (
                  <Badge key={t.id} tone="accent">{(p.traits[t.id] ?? 50) > 50 ? t.high : t.low}</Badge>
                ))}
                {p.tone_words.map((w) => <Badge key={w}>{w}</Badge>)}
              </div>
              {!editing && <Checkbox checked={createApi} onChange={setCreateApi}>Also create their API</Checkbox>}
              {error && <p className="text-sm text-bad">{error}</p>}
              {notice && <p className="text-sm text-ok">{notice}</p>}
              <Button className="w-full" disabled={!p.name.trim() || busy} onClick={hire}>
                {busy ? <Loader2 className="animate-spin" /> : editing ? <RotateCcw /> : <UserCheck />}{editing ? "Save new personality" : `Hire ${p.name || "agent"}`}</Button>
            </CardBody>
          </Card>
          {fresh && <NewKeyBanner api={fresh} onDone={() => setFresh(null)} />}

          <Card>
            <CardHeader title={<span className="flex items-center gap-2"><MessageSquare className="size-4 text-accent" />Interview</span>}
              description="Chat with the candidate as configured right now. Nothing is saved."
              actions={<Button size="sm" variant="ghost" onClick={() => startChat(p)}><X />Reset</Button>} />
            <div className="max-h-[26rem] min-h-40 space-y-2 overflow-y-auto px-5">
              {!chat.length && <p className="py-6 text-center text-xs text-faint"><Sparkles className="mx-auto mb-1 size-4" />Ask a question to see how {p.name || "they"} would answer.</p>}
              {chat.map((m, i) => (
                <div key={i} className={cn("flex gap-2", m.role === "user" && "justify-end")}>
                  {m.role === "assistant" && <span className="text-lg">{p.avatar}</span>}
                  <div className={cn("max-w-[85%] whitespace-pre-wrap rounded-lg px-3 py-2 text-sm", m.role === "user" ? "bg-accent text-accent-fg" : "bg-panel-2")}>{m.content}</div>
                </div>
              ))}
              {thinking && <p className="flex items-center gap-1.5 text-xs text-faint"><Loader2 className="size-3 animate-spin" />{p.name} is thinking…</p>}
              {chatError && <p className="text-xs text-bad">{chatError}</p>}
            </div>
            <form className="flex gap-2 p-4" onSubmit={(e) => { e.preventDefault(); send(); }}>
              <Input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Ask the candidate…" disabled={thinking} />
              <Button type="submit" size="icon" disabled={!draft.trim() || thinking || !p.name} aria-label="Send"><Send /></Button>
            </form>
          </Card>
          <p className="flex items-start gap-1.5 text-xs text-faint"><Briefcase className="mt-0.5 size-3.5 shrink-0" />Changes you make in this room apply everywhere the agent works: chat, tasks and every API connected to them.</p>
        </div>
      </div>
    </>
  );
}
