"use client";
import { BookOpen, FileText, FolderPlus, RefreshCw, Search, Trash2, Type, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Switch, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, qs } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";

type Source = { id: number; kind: "folder" | "file" | "text"; path: string; title: string; status: string; error: string; last_scanned_at: string | null };
type Kb = {
  id: number; name: string; description: string; enabled: boolean; auto_use: boolean; documents: number; chunks: number;
  embedded: number; sources: Source[]; updated_at: string;
};
type Doc = { id: number; source_id: number; path: string; title: string; size: number; chunks: number; error: string };
type Hit = { chunk_id: number; kb: string; title: string; path: string; heading: string; text: string; score: number; semantic: number; match: string[] };
type Status = { embedding_model: string | null; semantic: boolean; top_k: number; cloud: boolean; supported: string[] };

const STATUS_TONE: Record<string, Tone> = { ready: "ok", scanning: "info", pending: "neutral", error: "bad" };

function fmtSize(n: number) {
  return n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : n > 1e3 ? `${Math.round(n / 1e3)} KB` : `${n} B`;
}

async function toBase64(file: File): Promise<string> {
  const buf = new Uint8Array(await file.arrayBuffer());
  let bin = "";
  for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  return btoa(bin);
}

export default function KnowledgePage() {
  const kbs = useResource(() => get<Kb[]>("/api/knowledge"), [], ["knowledge."]);
  const status = useResource(() => get<Status>("/api/knowledge/status"), []);
  const [selected, setSelected] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (selected === null && kbs.data?.length) setSelected(kbs.data[0].id);
  }, [kbs.data, selected]);
  const kb = kbs.data?.find((k) => k.id === selected) ?? null;

  const act = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); await kbs.reload(); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };

  return (
    <>
      <PageHeader title="Knowledge"
        description="Your documents, indexed on this machine. Chats cite them, agents search them, and the Training Center teaches from them."
        actions={<Button onClick={() => setCreating(true)}><BookOpen />New knowledge base</Button>} />
      {status.data && (
        <div className="mb-4 flex flex-wrap gap-2 text-xs">
          <Badge tone={status.data.semantic ? "ok" : "warn"}>
            {status.data.semantic ? `meaning search: ${status.data.embedding_model}` : "keyword search only"}
          </Badge>
          {!status.data.semantic && <span className="text-muted">For search by meaning, run <code className="font-mono">ollama pull nomic-embed-text</code>.</span>}
          <Badge tone={status.data.cloud ? "warn" : "neutral"}>{status.data.cloud ? "cloud models may see passages" : "passages stay local"}</Badge>
        </div>
      )}
      <ErrorNote className="mb-4">{err ?? kbs.error}</ErrorNote>
      {!kbs.data?.length ? (
        <Card><Empty icon={<BookOpen />} title="No knowledge base yet">
          Create one, then add a folder, upload files or paste text.</Empty></Card>
      ) : (
        <div className="grid gap-6 xl:grid-cols-[280px_1fr]">
          <div className="space-y-2">
            {kbs.data.map((k) => (
              <button key={k.id} onClick={() => setSelected(k.id)}
                className={cn("w-full cursor-pointer rounded-xl border p-3 text-left transition-colors",
                  k.id === selected ? "border-accent bg-accent/10" : "border-line bg-panel hover:border-line-strong")}>
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">{k.name}</span>
                  {!k.enabled ? <Badge>off</Badge> : k.auto_use ? <Badge tone="ok">in chats</Badge> : <Badge>search only</Badge>}
                </div>
                <div className="mt-2 text-xs text-faint">{k.documents} documents · {k.chunks} passages</div>
              </button>
            ))}
          </div>
          {kb && <KbDetail kb={kb} supported={status.data?.supported ?? []} act={act} semantic={!!status.data?.semantic}
            onDeleted={() => { setSelected(null); kbs.reload(); }} />}
        </div>
      )}
      <CreateDialog open={creating} onClose={() => setCreating(false)}
        onCreated={(id) => { setCreating(false); kbs.reload(); setSelected(id); }} />
    </>
  );
}

function KbDetail({ kb, supported, semantic, act, onDeleted }: {
  kb: Kb; supported: string[]; semantic: boolean; act: (fn: () => Promise<unknown>) => Promise<void>; onDeleted: () => void;
}) {
  const docs = useResource(() => get<Doc[]>(`/api/knowledge/${kb.id}/documents`), [kb.id], ["knowledge."]);
  const [folder, setFolder] = useState("");
  const [paste, setPaste] = useState<{ title: string; content: string } | null>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Hit[] | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const upload = async (files: FileList | null) => {
    if (!files) return;
    for (const f of Array.from(files)) {
      setUploading(f.name);
      await act(async () => post(`/api/knowledge/${kb.id}/sources/upload`, { filename: f.name, content_base64: await toBase64(f) }));
    }
    setUploading(null);
    if (fileRef.current) fileRef.current.value = "";
    docs.reload();
  };
  const runSearch = async () => {
    if (!q.trim()) return;
    await act(async () => setHits(await get<Hit[]>(`/api/knowledge/search${qs({ q, kb_id: kb.id, limit: 8 })}`)));
  };

  return (
    <div className="min-w-0 space-y-6">
      <Card>
        <CardHeader title={kb.name} description={kb.description || "No description"}
          actions={<Button variant="ghost" size="icon" aria-label="Delete knowledge base"
            onClick={() => confirm(`Delete '${kb.name}'? Only the index is removed; your files are not touched.`) &&
              act(() => del(`/api/knowledge/${kb.id}`)).then(onDeleted)}><Trash2 /></Button>} />
        <CardBody className="grid gap-3 md:grid-cols-3">
          <label className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2.5 text-sm md:col-span-2">
            <span>Use in chats<span className="block text-xs text-muted">Add relevant passages to every chat, with citations. Off: only agents and Training use it.</span></span>
            <Switch checked={kb.auto_use} onChange={(v) => act(() => patch(`/api/knowledge/${kb.id}`, { auto_use: v }))} />
          </label>
          <label className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2.5 text-sm">
            <span>Enabled</span>
            <Switch checked={kb.enabled} onChange={(v) => act(() => patch(`/api/knowledge/${kb.id}`, { enabled: v }))} />
          </label>
          <div className="text-sm text-muted md:col-span-3">
            {kb.documents} documents · {kb.chunks} passages
            {semantic ? ` · ${kb.embedded}/${kb.chunks} indexed for meaning search${kb.embedded < kb.chunks ? " (in progress)" : ""}` : ""}
          </div>
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="Sources" description={`Folders are watched and rescanned every 15 minutes. Supported: ${supported.join(" ")}`} />
        <CardBody className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <Input className="min-w-64 flex-1 font-mono text-xs" value={folder} onChange={(e) => setFolder(e.target.value)}
              placeholder="/Users/you/Documents/notes" onKeyDown={(e) => e.key === "Enter" && folder.trim() &&
                act(() => post(`/api/knowledge/${kb.id}/sources/folder`, { path: folder.trim() })).then(() => setFolder(""))} />
            <Button disabled={!folder.trim()} onClick={() => act(() => post(`/api/knowledge/${kb.id}/sources/folder`, { path: folder.trim() })).then(() => setFolder(""))}>
              <FolderPlus />Add folder</Button>
            <Button variant="secondary" disabled={!!uploading} onClick={() => fileRef.current?.click()}>
              <Upload />{uploading ? `Uploading ${uploading}…` : "Upload files"}</Button>
            <input ref={fileRef} type="file" multiple hidden accept={supported.join(",")} onChange={(e) => upload(e.target.files)} />
            <Button variant="secondary" onClick={() => setPaste({ title: "", content: "" })}><Type />Paste text</Button>
          </div>
          {kb.sources.length === 0 ? <p className="text-sm text-muted">No sources yet.</p> : (
            <ul className="divide-y divide-line rounded-lg border border-line">
              {kb.sources.map((s) => (
                <li key={s.id} className="flex items-center gap-3 px-3 py-2 text-sm">
                  <Badge tone={STATUS_TONE[s.status] ?? "neutral"}>{s.status}</Badge>
                  <span className="text-xs text-faint">{s.kind}</span>
                  <span className="min-w-0 flex-1 truncate font-mono text-xs" title={s.path}>{s.kind === "folder" ? s.path : s.title}</span>
                  {s.error && <span className="max-w-64 truncate text-xs text-bad" title={s.error}>{s.error}</span>}
                  {s.last_scanned_at && <span className="text-xs text-faint">{timeAgo(s.last_scanned_at)}</span>}
                  {s.kind === "folder" && <Button size="sm" variant="ghost" aria-label="Rescan" disabled={s.status === "scanning"}
                    onClick={() => act(() => post(`/api/knowledge/sources/${s.id}/rescan`))}><RefreshCw /></Button>}
                  <Button size="sm" variant="ghost" aria-label="Remove source"
                    onClick={() => act(() => del(`/api/knowledge/sources/${s.id}`)).then(docs.reload)}><Trash2 /></Button>
                </li>
              ))}
            </ul>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="Try a search" description="What a chat or agent would find for this question." />
        <CardBody className="space-y-3">
          <div className="flex gap-2">
            <Input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && runSearch()}
              placeholder="e.g. what is our refund policy for damaged items?" />
            <Button onClick={runSearch}><Search />Search</Button>
          </div>
          {hits && (hits.length === 0 ? <p className="text-sm text-muted">Nothing relevant found.</p> : (
            <ol className="space-y-2">
              {hits.map((h, i) => (
                <li key={h.chunk_id} className="rounded-lg border border-line p-3 text-sm">
                  <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
                    <span className="text-faint">[{i + 1}]</span>
                    <span className="font-medium">{h.title}{h.heading && h.heading !== h.title ? ` › ${h.heading}` : ""}</span>
                    {h.match.map((m) => <Badge key={m} tone={m === "meaning" ? "accent" : "neutral"}>{m}</Badge>)}
                    <span className="ml-auto truncate font-mono text-faint" title={h.path}>{h.path}</span>
                  </div>
                  <div className="line-clamp-4 whitespace-pre-wrap text-muted">{h.text}</div>
                </li>
              ))}
            </ol>
          ))}
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={`Documents (${docs.data?.length ?? 0})`} />
        {!docs.data?.length ? <Empty icon={<FileText />} title="No documents yet" /> : (
          <ul className="max-h-96 divide-y divide-line overflow-y-auto">
            {docs.data.map((d) => (
              <li key={d.id} className="flex items-center gap-3 px-5 py-2 text-sm">
                <FileText className="size-4 shrink-0 text-faint" />
                <span className="min-w-0 flex-1 truncate" title={d.path}>{d.title}<span className="ml-2 font-mono text-xs text-faint">{d.path}</span></span>
                {d.error ? <Badge tone="bad" title={d.error}>skipped</Badge> : <span className="text-xs text-faint">{d.chunks} passages</span>}
                <span className="w-16 text-right text-xs text-faint">{fmtSize(d.size)}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Dialog open={paste !== null} onClose={() => setPaste(null)} title="Paste text" wide>
        {paste && (
          <div className="space-y-4">
            <Field label="Title"><Input value={paste.title} onChange={(e) => setPaste({ ...paste, title: e.target.value })} placeholder="Team handbook" /></Field>
            <Field label="Text (Markdown headings become sections)">
              <Textarea rows={12} value={paste.content} onChange={(e) => setPaste({ ...paste, content: e.target.value })} /></Field>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setPaste(null)}>Cancel</Button>
              <Button disabled={!paste.title.trim() || !paste.content.trim()}
                onClick={() => act(() => post(`/api/knowledge/${kb.id}/sources/text`, paste)).then(() => { setPaste(null); docs.reload(); })}>Add</Button>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
}

function CreateDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: number) => void }) {
  const [f, setF] = useState({ name: "", description: "", auto_use: true });
  const [err, setErr] = useState<string | null>(null);
  const submit = async () => {
    setErr(null);
    try {
      const k = await post<Kb>("/api/knowledge", f);
      setF({ name: "", description: "", auto_use: true });
      onCreated(k.id);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <Dialog open={open} onClose={onClose} title="New knowledge base">
      <div className="space-y-4">
        <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Company handbook" /></Field>
        <Field label="Description"><Textarea rows={2} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></Field>
        <label className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2.5 text-sm">
          <span>Use in chats<span className="block text-xs text-muted">Add relevant passages to chats automatically.</span></span>
          <Switch checked={f.auto_use} onChange={(v) => setF({ ...f, auto_use: v })} />
        </label>
        <ErrorNote>{err}</ErrorNote>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={!f.name.trim()} onClick={submit}>Create</Button>
        </div>
      </div>
    </Dialog>
  );
}
