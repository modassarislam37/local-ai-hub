"use client";
import { BookmarkPlus, Eraser, FileText, ThumbsDown, ThumbsUp, MessageSquarePlus, Search, Send, Square, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ModelOptions, useModelChoices } from "@/components/model-options";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/form";
import { Empty, ErrorNote } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, qs, streamChat, type Agent, type Conversation, type KnowledgeSource, type Message, type Model } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";

export default function ChatPage() {
  const [query, setQuery] = useState("");
  const convs = useResource(() => get<Conversation[]>(`/api/conversations${qs({ q: query })}`), [query]);
  const choices = useModelChoices();
  const models = { data: choices.models };
  const agents = useResource(() => get<Agent[]>("/api/agents"), []);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [conv, setConv] = useState<Conversation | null>(null);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState<string | null>(null);
  const [meta, setMeta] = useState<{ model: string; provider: string; memory: number; sources: number; note: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [savedId, setSavedId] = useState<number | null>(null);
  const abort = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (activeId == null && convs.data?.length) setActiveId(convs.data[0].id);
  }, [convs.data, activeId]);

  useEffect(() => {
    if (activeId == null) {
      setConv(null);
      return;
    }
    get<Conversation>(`/api/conversations/${activeId}`).then(setConv).catch((e) => setError(String(e.message ?? e)));
  }, [activeId]);

  useEffect(() => {
    // Statement body on purpose: scrollIntoView returns a Promise in newer browsers,
    // and an effect must not return anything but a cleanup function.
    bottom.current?.scrollIntoView({ block: "end" });
  }, [conv?.messages?.length, streaming]);

  const newConversation = async () => {
    const c = await post<Conversation>("/api/conversations", { agent_id: conv?.agent_id ?? null,
      provider_id: conv?.provider_id ?? null, model_name: conv?.model_name ?? null });
    await convs.reload();
    setActiveId(c.id);
  };

  const updateConv = async (fields: Partial<Conversation>) => {
    if (!conv) return;
    const c = await patch<Conversation>(`/api/conversations/${conv.id}`, fields);
    setConv({ ...conv, ...c, messages: conv.messages });
  };

  const send = async () => {
    const text = input.trim();
    if (!text || streaming != null) return;
    setError(null);
    let target = conv;
    if (!target) {
      target = await post<Conversation>("/api/conversations", {});
      target.messages = [];
      setActiveId(target.id);
      setConv(target);
    }
    setInput("");
    setStreaming("");
    abort.current = new AbortController();
    let acc = "";
    const id = target.id;
    try {
      await streamChat(id, text, (e) => {
        if (e.type === "start") {
          setMeta({ model: e.model, provider: e.provider, memory: e.memory_ids.length, sources: e.sources?.length ?? 0, note: e.knowledge_note ?? null });
          setConv((c) => (c && c.id === id ? { ...c, messages: [...(c.messages ?? []), e.user_message] } : c));
        } else if (e.type === "token") {
          acc += e.content;
          setStreaming(acc);
        } else {
          if (e.type === "error") setError(e.error);
          setConv((c) => (c && c.id === id ? { ...c, messages: [...(c.messages ?? []), e.message] } : c));
        }
      }, abort.current.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError((e as Error).message);
      else {
        // Stopped by the user: the server keeps the partial reply; reload it.
        setTimeout(() => get<Conversation>(`/api/conversations/${id}`).then(setConv), 300);
      }
    } finally {
      setStreaming(null);
      abort.current = null;
      convs.reload();
    }
  };

  const rate = async (m: Message, rating: 1 | -1) => {
    const next = m.meta?.feedback === rating ? 0 : rating;
    try {
      await post(`/api/conversations/${m.conversation_id}/messages/${m.id}/feedback`, { rating: next });
      setConv((c) => c && { ...c, messages: c.messages?.map((x) => x.id === m.id ? { ...x, meta: { ...x.meta, feedback: next || null } } : x) });
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const remember = async (m: Message) => {
    try {
      await post(`/api/conversations/${m.conversation_id}/messages/${m.id}/remember`);
      setSavedId(m.id);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const modelValue = conv?.model_name ? `${conv.provider_id ?? ""}::${conv.model_name}` : "";
  const agentName = agents.data?.find((a) => a.id === conv?.agent_id)?.name;

  return (
    <div className="-mx-8 -my-7 flex h-screen">
      {/* conversation list */}
      <div className="flex w-72 shrink-0 flex-col border-r border-line">
        <div className="space-y-2 border-b border-line p-3">
          <Button className="w-full" onClick={newConversation}><MessageSquarePlus />New conversation</Button>
          <div className="relative">
            <Search className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-faint" />
            <Input className="pl-8" placeholder="Search conversations" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
        </div>
        <div className="flex-1 overflow-y-auto p-2">
          {convs.data?.map((c) => (
            <button key={c.id} onClick={() => setActiveId(c.id)}
              className={cn("w-full cursor-pointer rounded-md px-3 py-2 text-left transition-colors",
                c.id === activeId ? "bg-panel-2" : "hover:bg-panel-2/50")}>
              <div className="truncate text-sm">{c.title}</div>
              <div className="mt-0.5 text-[11px] text-faint">{c.message_count} messages · {timeAgo(c.updated_at)}</div>
            </button>
          ))}
          {convs.data?.length === 0 && <p className="p-3 text-xs text-faint">No conversations yet.</p>}
        </div>
      </div>

      {/* active conversation */}
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-6 py-3">
          <h2 className="mr-auto truncate text-sm font-semibold">{conv?.title ?? "AI Chat"}</h2>
          <Select className="w-48" value={conv?.agent_id ?? ""} disabled={!conv}
            onChange={(e) => updateConv({ agent_id: e.target.value ? Number(e.target.value) : null })}>
            <option value="">No agent</option>
            {agents.data?.filter((a) => a.enabled).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </Select>
          <Select className="w-64" value={modelValue} disabled={!conv}
            onChange={(e) => {
              const [pid, ...name] = e.target.value.split("::");
              updateConv({ provider_id: pid ? Number(pid) : null, model_name: name.join("::") || null });
            }}>
            <option value="">{agentName ? "Agent's model / default" : "Default model"}</option>
            <ModelOptions models={choices.models} routes={choices.routes} />
          </Select>
          <Button variant="ghost" size="icon" title="Clear messages" disabled={!conv?.messages?.length}
            onClick={async () => { await post(`/api/conversations/${conv!.id}/clear`); setConv({ ...conv!, messages: [] }); convs.reload(); }}>
            <Eraser />
          </Button>
          <Button variant="ghost" size="icon" title="Delete conversation" disabled={!conv}
            onClick={async () => { await del(`/api/conversations/${conv!.id}`); setActiveId(null); setConv(null); convs.reload(); }}>
            <Trash2 />
          </Button>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-6">
          <div className="mx-auto max-w-3xl space-y-5">
            {!conv?.messages?.length && streaming == null && (
              <Empty icon={<MessageSquarePlus />} title="Start a conversation">
                Messages are sent to a model running on this machine and saved to the local database.
                {models.data?.length === 0 && " No model is available yet — see the Models page."}
              </Empty>
            )}
            {conv?.messages?.map((m) => (
              <div key={m.id} className={cn("group flex", m.role === "user" ? "justify-end" : "justify-start")}>
                <div className={cn("max-w-[85%] rounded-xl px-4 py-2.5 text-sm leading-relaxed",
                  m.role === "user" ? "bg-accent/15 text-fg" : "border border-line bg-panel",
                  m.status === "error" && "border-bad/40 text-bad")}>
                  <div className="whitespace-pre-wrap break-words">{m.content}</div>
                  {Array.isArray(m.meta?.sources) && (m.meta.sources as KnowledgeSource[]).length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5 border-t border-line pt-2">
                      {(m.meta.sources as KnowledgeSource[]).map((s) => (
                        <span key={s.n} title={`${s.kb}: ${s.path}`}
                          className="inline-flex max-w-64 items-center gap-1 rounded-md border border-line bg-panel-2 px-1.5 py-0.5 text-[11px] text-muted">
                          <FileText className="size-3 shrink-0" /><span className="text-faint">[{s.n}]</span>
                          <span className="truncate">{s.title}{s.heading && s.heading !== s.title ? ` › ${s.heading}` : ""}</span>
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="mt-1.5 flex items-center gap-2 text-[11px] text-faint">
                    {m.role === "assistant" && m.model_name && <span>{m.model_name}</span>}
                    {m.status === "partial" && <Badge tone="warn">stopped</Badge>}
                    <span>{timeAgo(m.created_at)}</span>
                    {m.role === "assistant" && m.status !== "error" && ([1, -1] as const).map((r) => {
                      const on = m.meta?.feedback === r;
                      const Icon = r === 1 ? ThumbsUp : ThumbsDown;
                      return (
                        <button key={r} onClick={() => rate(m, r)} aria-pressed={on}
                          title={r === 1 ? "Good answer (Autopilot learns from this)" : "Bad answer (Autopilot will train on questions like this)"}
                          className={cn("cursor-pointer transition-opacity hover:text-accent",
                            on ? (r === 1 ? "text-ok" : "text-bad") : "opacity-0 group-hover:opacity-100")}>
                          <Icon className="size-3.5" />
                        </button>
                      );
                    })}
                    <button onClick={() => remember(m)} title="Save to long-term memory"
                      className="ml-1 cursor-pointer opacity-0 transition-opacity group-hover:opacity-100 hover:text-accent">
                      {savedId === m.id ? "saved to memory" : <BookmarkPlus className="size-3.5" />}
                    </button>
                  </div>
                </div>
              </div>
            ))}
            {streaming != null && (
              <div className="flex justify-start">
                <div className="max-w-[85%] rounded-xl border border-line bg-panel px-4 py-2.5 text-sm leading-relaxed">
                  <div className="whitespace-pre-wrap break-words">{streaming || <span className="animate-pulse text-faint">thinking…</span>}</div>
                  {meta && <div className="mt-1.5 text-[11px] text-faint">{meta.model} · {meta.provider}{meta.memory ? ` · ${meta.memory} memories used` : ""}{meta.sources ? ` · ${meta.sources} document passages` : ""}{meta.note ? ` · ${meta.note}` : ""}</div>}
                </div>
              </div>
            )}
            <div ref={bottom} />
          </div>
        </div>

        <div className="border-t border-line px-6 py-4">
          <div className="mx-auto max-w-3xl">
            <ErrorNote className="mb-3">{error}</ErrorNote>
            <div className="flex items-end gap-2">
              <Textarea rows={2} className="min-h-[44px] resize-none" placeholder="Message your local model…  (Enter to send, Shift+Enter for newline)"
                value={input} onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
              {streaming != null ? (
                <Button variant="secondary" onClick={() => abort.current?.abort()}><Square />Stop</Button>
              ) : (
                <Button onClick={send} disabled={!input.trim()}><Send />Send</Button>
              )}
            </div>
            <p className="mt-2 text-[11px] text-faint">
              {agentName ? `Chatting with ${agentName}. ` : ""}Chat never runs tools — use Tasks for tool-using work under governance.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
