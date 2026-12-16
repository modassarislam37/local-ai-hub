// Typed client for the Local AI Hub REST API.

export function apiBase(): string {
  if (process.env.NEXT_PUBLIC_API_URL) return process.env.NEXT_PUBLIC_API_URL;
  if (typeof window !== "undefined" && window.location.port === "3000") return "http://127.0.0.1:8765";
  return "";
}

export function wsUrl(): string {
  const base = apiBase() || (typeof window !== "undefined" ? window.location.origin : "");
  return base.replace(/^http/, "ws") + "/ws";
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function detailMessage(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail))
    return detail.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
  return JSON.stringify(detail);
}

/** Fired when the session is missing or expired; the shell sends the user to /login. */
export const UNAUTHORIZED_EVENT = "hub:unauthorized";

export async function api<T = unknown>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...rest } = init;
  const res = await fetch(apiBase() + path, {
    ...rest,
    credentials: "include",
    headers: { ...(json !== undefined ? { "Content-Type": "application/json" } : {}), ...rest.headers },
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  if (res.status === 401 && !path.startsWith("/api/auth/") && typeof window !== "undefined")
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  if (!res.ok) {
    let msg = res.statusText;
    try {
      msg = detailMessage((await res.json()).detail);
    } catch {}
    throw new ApiError(res.status, msg);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const get = <T>(p: string) => api<T>(p);
export const post = <T>(p: string, json?: unknown) => api<T>(p, { method: "POST", json: json ?? {} });
export const patch = <T>(p: string, json: unknown) => api<T>(p, { method: "PATCH", json });
export const put = <T>(p: string, json: unknown) => api<T>(p, { method: "PUT", json });
export const del = (p: string) => api<void>(p, { method: "DELETE" });

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : "";
}

// ------------------------------------------------------------------ types
export type Provider = {
  id: number; name: string; kind: "ollama" | "openai_compat" | "anthropic" | "test"; base_url: string; enabled: boolean;
  auto_discovered: boolean; api_key_env: string | null; status: "online" | "offline" | "error" | "unknown";
  version: string | null; last_error: string | null; latency_ms: number | null; last_checked_at: string | null;
  model_count: number; is_cloud: boolean; has_secret: boolean;
};
export type Model = {
  id: number; provider_id: number; provider_name: string; provider_kind: string; provider_status: string;
  name: string; is_cloud: boolean; family: string | null; parameter_size: string | null; quantization: string | null;
  size_bytes: number | null; context_length: number | null; details: Record<string, unknown>; available: boolean;
  last_seen_at: string | null;
};
export type Mode = "supervised" | "controlled" | "restricted";
export type Agent = {
  id: number; name: string; description: string; role: string; system_prompt: string; provider_id: number | null;
  model_name: string | null; temperature: number; max_tokens: number | null; tools: string[];
  preapproved_tools: string[]; allowed_directories: string[]; autonomy_mode: Mode | null; memory_enabled: boolean;
  memory_window: number; execution_mode: "interactive" | "task"; max_steps: number; enabled: boolean;
  status: string; ready: boolean; readiness: string; created_at: string; updated_at: string;
  persona?: Persona | null;
};
export type Persona = {
  name: string; avatar: string; role: string; tagline: string; backstory: string; traits: Record<string, number>;
  tone_words: string[]; speaking_style: string; language: string; expertise: string[]; goals: string;
  do: string[]; dont: string[]; greeting: string; catchphrases: string[];
  examples: { user: string; agent: string }[]; extra_instructions: string;
};
export type Message = {
  id: number; conversation_id: number; role: "user" | "assistant" | "system"; content: string;
  model_name: string | null; status: string; meta: Record<string, unknown>; created_at: string;
};
export type Conversation = {
  id: number; title: string; agent_id: number | null; provider_id: number | null; model_name: string | null;
  created_at: string; updated_at: string; message_count: number; messages?: Message[];
  api_key_id?: number | null; session_key?: string | null;
};
export type Step = {
  id: number; task_id: number; index: number; kind: string; description: string; thought: string | null;
  tool_name: string | null; tool_args: Record<string, unknown>; status: string; result: Record<string, unknown>;
  verification: { passed?: boolean; checks?: unknown[]; warnings?: string[] } & Record<string, unknown>;
  error: string | null; approval_id: number | null; started_at: string | null; finished_at: string | null;
};
export type Task = {
  id: number; objective: string; agent_id: number | null; provider_id: number | null; model_name: string | null;
  autonomy_mode: Mode; status: string; plan: string[]; report: string | null;
  verification: { passed?: boolean; checks?: { name: string; passed: boolean; detail: string }[]; warnings?: string[] };
  error: string | null; resumable: boolean; max_steps: number; attempt: number; created_at: string;
  started_at: string | null; finished_at: string | null; steps?: Step[];
};
export type Approval = {
  id: number; task_id: number | null; step_id: number | null; agent_id: number | null; tool_name: string;
  args: Record<string, unknown>; risk_level: string; reason: string; status: string; note: string | null;
  created_at: string; decided_at: string | null;
};
export type MemoryRecord = {
  id: number; kind: string; title: string; content: string; tags: string[]; importance: number; source: string;
  agent_id: number | null; task_id: number | null; conversation_id: number | null; api_key_id: number | null;
  access_count: number; last_accessed_at: string | null; created_at: string; score?: number;
};
export type ToolDef = {
  name: string; description: string; risk_level: "low" | "medium" | "high"; mutating: boolean; enabled: boolean;
  timeout_seconds: number; input_schema: Record<string, unknown>;
};
export type ToolExecution = {
  id: number; tool_name: string; agent_id: number | null; task_id: number | null; step_id: number | null;
  args: Record<string, unknown>; status: string; decision: string; error: string | null; duration_ms: number | null;
  created_at: string; result_preview: string | null;
};
export type Policy = { id: number; value: string; access: string; enabled: boolean };
export type LogEntry = {
  id: number; ts: string; category: string; action: string; level: string; actor: string; message: string;
  agent_id: number | null; task_id: number | null; details?: Record<string, unknown>;
};
export type Dashboard = {
  providers: Provider[]; models_available: number;
  agents: { total: number; enabled: number; running: number };
  tasks: { active: Task[]; by_status: Record<string, number> };
  pending_approvals: number; memory_records: number; recent_activity: LogEntry[];
  system: { version: string; uptime_seconds: number; database: string; bind: string; database_ok: boolean };
};
export type SettingsResponse = {
  values: Record<string, unknown>;
  environment: { host: string; port: number; data_dir: string; database: string; test_provider_enabled: boolean;
    discovery_enabled: boolean };
};

// ------------------------------------------------------------------ chat streaming (SSE over fetch)
export type KnowledgeSource = { n: number; title: string; heading: string; path: string; kb: string; chunk_id: number; doc_id: number };
export type ChatEvent =
  | { type: "start"; user_message: Message; model: string; provider: string; memory_ids: number[];
      sources?: KnowledgeSource[]; knowledge_note?: string | null }
  | { type: "token"; content: string }
  | { type: "done"; message: Message }
  | { type: "error"; error: string; message: Message };

export async function streamChat(
  conversationId: number, content: string, onEvent: (e: ChatEvent) => void, signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${apiBase()}/api/conversations/${conversationId}/messages`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }), signal,
    credentials: "include",
  });
  if (!res.ok || !res.body) {
    let msg = res.statusText;
    try { msg = detailMessage((await res.json()).detail); } catch {}
    throw new ApiError(res.status, msg);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    buf = parseSSE(buf, onEvent);
  }
  parseSSE(buf + "\n\n", onEvent);
}

/** Parses complete SSE frames from buf, emits them, returns the unconsumed remainder. */
export function parseSSE(buf: string, onEvent: (e: ChatEvent) => void): string {
  let idx: number;
  while ((idx = buf.indexOf("\n\n")) !== -1) {
    const frame = buf.slice(0, idx);
    buf = buf.slice(idx + 2);
    const data = frame.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trim()).join("");
    if (data) onEvent(JSON.parse(data));
  }
  return buf;
}

export type ApiKey = {
  id: number; name: string; prefix: string; description: string; allowed_models: string[]; allow_agents: boolean;
  allow_cloud: boolean; agent_id: number | null; agent_name: string | null; owner_user_id: number | null;
  store_history: boolean; use_mind: boolean; conversation_count: number; memory_count: number;
  rate_limit_per_minute: number | null; daily_token_limit?: number | null; tokens_today?: number | null; enabled: boolean; request_count: number; prompt_tokens: number;
  completion_tokens: number; last_used_at: string | null; created_at: string; key?: string;
};

export type User = {
  id: number; username: string; display_name: string; is_admin: boolean; created_at: string; last_login_at: string | null;
};
export type AuthStatus = { setup_required: boolean; authenticated: boolean; user: User | null };

export type Skill = {
  name: string; description: string; category: string; source: "user" | "bundled"; tags: string[];
  version: string | null; author: string | null; files: string[]; enabled: boolean; content?: string;
};

export type MindMerge = {
  id: number; source_type: string; source_id: number | null; source: string; memories_added: number;
  examples_added: number; created_at: string;
};
export type MindStatus = {
  knowledge: number; examples: number; undistilled: number; merges: MindMerge[]; mlx_available: boolean | null; python: string;
};
export type MindJob = {
  id: number; kind: "distill" | "export" | "finetune"; status: string; params: Record<string, unknown>;
  result: Record<string, unknown>; created_at: string; finished_at: string | null; log?: string;
};
export type MindExample = { id: number; prompt: string; response: string; source: string; distilled: boolean; created_at: string };

export type RouteTarget = { provider_id: number | null; model: string; provider_name?: string | null; is_cloud?: boolean; status?: string };
export type ModelRoute = {
  id: number; name: string; description: string; strategy: "fallback" | "round_robin"; targets: RouteTarget[];
  enabled: boolean; created_at: string; updated_at: string;
};
export type Preset = { id: string; name: string; kind: "openai_compat" | "anthropic"; base_url: string; key_url: string };
