"use client";
import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { apiBase, type ApiKey } from "@/lib/api";

export function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button size="sm" variant="secondary" onClick={async () => {
      try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch {}
    }}>{done ? <Check /> : <Copy />}{done ? "Copied" : "Copy"}</Button>
  );
}

export function Code({ children }: { children: string }) {
  return (
    <div className="relative">
      <pre className="overflow-x-auto rounded-md border border-line bg-bg p-3 font-mono text-[12px] leading-relaxed text-muted">{children}</pre>
      <div className="absolute top-2 right-2"><CopyButton text={children} /></div>
    </div>
  );
}

export function useOrigin() {
  const [origin, setOrigin] = useState("http://127.0.0.1:8765");
  useEffect(() => setOrigin(apiBase() || window.location.origin), []);
  return origin;
}

/** Shown once, right after an API is created: the key plus a copy-paste quick start. */
export function NewKeyBanner({ api, onDone }: { api: ApiKey; onDone: () => void }) {
  const origin = useOrigin();
  const quick = `curl ${origin}/v1/respond \\
  -H "Authorization: Bearer ${api.key}" \\
  -H "Content-Type: application/json" \\
  -d '{"input": "Hello!", "session_id": "user-123"}'`;
  return (
    <div className="mb-6 space-y-3 rounded-xl border border-ok/30 bg-ok/5 p-4">
      <p className="text-sm font-medium text-ok">
        {api.agent_name ? <>API for agent <b>{api.agent_name}</b> is ready.</> : <>API <b>{api.name}</b> is ready.</>} Copy the key now; it won&apos;t be shown again.
      </p>
      <div className="flex items-center gap-2">
        <code className="flex-1 truncate rounded-md border border-line bg-bg px-3 py-2 font-mono text-sm">{api.key}</code>
        <CopyButton text={api.key ?? ""} />
        <Button size="sm" variant="ghost" onClick={onDone}>Done</Button>
      </div>
      <Code>{quick}</Code>
    </div>
  );
}

