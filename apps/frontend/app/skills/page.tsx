"use client";
import { FileText, Pencil, Plus, Sparkles, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Field, Input, Switch, Textarea } from "@/components/ui/form";
import { Dialog, Empty, ErrorNote, PageHeader } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, patch, post, put, type Skill } from "@/lib/api";
import { cn } from "@/lib/utils";

type Editor = { mode: "create" | "edit"; name: string; description: string; category: string; content: string };

export default function SkillsPage() {
  const list = useResource(() => get<Skill[]>("/api/skills"), []);
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const detail = useResource(() => (selected ? get<Skill>(`/api/skills/${selected}`) : Promise.resolve(null)), [selected]);
  const [file, setFile] = useState<{ path: string; content: string } | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const groups = useMemo(() => {
    const ql = q.toLowerCase();
    const out = new Map<string, Skill[]>();
    for (const s of list.data ?? []) {
      if (ql && !`${s.name} ${s.description} ${s.category} ${s.tags.join(" ")}`.toLowerCase().includes(ql)) continue;
      out.set(s.category, [...(out.get(s.category) ?? []), s]);
    }
    return [...out.entries()];
  }, [list.data, q]);

  const run = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); list.reload(); detail.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const save = () => editor && run(async () => {
    if (editor.mode === "create") {
      await post("/api/skills", { name: editor.name, description: editor.description, content: editor.content, category: editor.category || null });
    } else {
      await put(`/api/skills/${editor.name}`, { content: editor.content });
    }
    setSelected(editor.name); setEditor(null);
  });
  const s = detail.data;
  const counts = { total: list.data?.length ?? 0, user: list.data?.filter((x) => x.source === "user").length ?? 0 };

  return (
    <>
      <PageHeader title="Skills"
        description={`Reusable procedures agents load when a task matches: ${counts.total} skills, ${counts.user} yours. Agents with skill_manage write new ones as they learn. Library from Hermes Agent (MIT).`}
        actions={<Button onClick={() => setEditor({ mode: "create", name: "", description: "", category: "custom", content: "## When to use\n\n## Steps\n1. \n" })}><Plus />New skill</Button>} />
      <ErrorNote className="mb-4">{err ?? list.error}</ErrorNote>
      <div className="grid gap-6 xl:grid-cols-[380px_1fr]">
        <Card className="self-start">
          <div className="border-b border-line p-3"><Input placeholder="Search skills…" value={q} onChange={(e) => setQ(e.target.value)} /></div>
          <div className="max-h-[70vh] overflow-y-auto">
            {groups.map(([cat, items]) => (
              <div key={cat}>
                <div className="sticky top-0 bg-panel px-4 pt-3 pb-1 text-[11px] font-medium tracking-wide text-faint uppercase">{cat}</div>
                {items.map((k) => (
                  <div key={k.name} className={cn("flex items-center gap-2 px-4 py-1.5", selected === k.name && "bg-panel-2")}>
                    <button onClick={() => { setSelected(k.name); setFile(null); }} className={cn("min-w-0 flex-1 cursor-pointer text-left", !k.enabled && "opacity-50")}>
                      <div className="flex items-center gap-1.5 text-sm"><span className="truncate">{k.name}</span>{k.source === "user" && <Badge tone="accent">yours</Badge>}</div>
                      <div className="truncate text-xs text-faint">{k.description}</div>
                    </button>
                    <Switch checked={k.enabled} onChange={(v) => run(() => patch(`/api/skills/${k.name}`, { enabled: v }))} label={`Enable ${k.name}`} />
                  </div>
                ))}
              </div>
            ))}
            {!groups.length && <Empty icon={<Sparkles />} title="No skills match" />}
          </div>
        </Card>

        <Card className="self-start">
          {!s ? <Empty icon={<Sparkles />} title="Pick a skill">Agents see each skill&apos;s name and description, then load the full text with <code className="font-mono">skill_view</code> when it&apos;s relevant.</Empty> : (
            <>
              <CardHeader title={s.name} description={s.description} actions={<div className="flex gap-1">
                <Button size="sm" variant="secondary" onClick={() => setEditor({ mode: "edit", name: s.name, description: s.description, category: s.category, content: s.content ?? "" })}><Pencil />Edit</Button>
                {s.source === "user" && <Button size="sm" variant="ghost" title="Delete" onClick={() => { if (confirm(`Delete skill "${s.name}"?`)) run(async () => { await del(`/api/skills/${s.name}`); setSelected(null); }); }}><Trash2 /></Button>}
              </div>} />
              <CardBody className="space-y-4">
                <div className="flex flex-wrap gap-1">
                  <Badge tone={s.source === "user" ? "accent" : "neutral"}>{s.source === "user" ? "your skill" : "bundled (edits make your own copy)"}</Badge>
                  {s.version && <Badge>v{s.version}</Badge>}
                  {s.author && <Badge>{s.author}</Badge>}
                  {s.tags.map((t) => <Badge key={t} tone="info">{t}</Badge>)}
                </div>
                {!!s.files.length && (
                  <div className="flex flex-wrap gap-1.5">
                    <button className={cn("cursor-pointer rounded-md border px-2 py-0.5 text-xs", !file ? "border-accent text-fg" : "border-line text-muted")} onClick={() => setFile(null)}>SKILL.md</button>
                    {s.files.map((f) => (
                      <button key={f} className={cn("flex cursor-pointer items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-xs", file?.path === f ? "border-accent text-fg" : "border-line text-muted")}
                        onClick={() => run(async () => { const r = await get<{ content: string }>(`/api/skills/${s.name}/file?path=${encodeURIComponent(f)}`); setFile({ path: f, content: r.content }); })}>
                        <FileText className="size-3" />{f}
                      </button>
                    ))}
                  </div>
                )}
                <pre className="max-h-[60vh] overflow-auto rounded-md border border-line bg-bg p-4 font-mono text-[12px] leading-relaxed whitespace-pre-wrap text-muted">{file ? file.content : s.content}</pre>
              </CardBody>
            </>
          )}
        </Card>
      </div>

      <Dialog open={!!editor} onClose={() => setEditor(null)} title={editor?.mode === "create" ? "New skill" : `Edit ${editor?.name}`} wide>
        {editor && (
          <div className="space-y-4">
            {editor.mode === "create" && (
              <>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Name" hint="lowercase, e.g. weekly-report"><Input value={editor.name} onChange={(e) => setEditor({ ...editor, name: e.target.value.toLowerCase().replace(/\s+/g, "-") })} /></Field>
                  <Field label="Category"><Input value={editor.category} onChange={(e) => setEditor({ ...editor, category: e.target.value.toLowerCase() })} /></Field>
                </div>
                <Field label="Description" hint="One line: when should an agent use this skill?"><Input value={editor.description} onChange={(e) => setEditor({ ...editor, description: e.target.value })} /></Field>
              </>
            )}
            <Field label={editor.mode === "create" ? "Instructions (Markdown)" : "SKILL.md (front matter + Markdown)"}>
              <Textarea rows={18} className="font-mono text-xs" value={editor.content} onChange={(e) => setEditor({ ...editor, content: e.target.value })} />
            </Field>
            <div className="flex justify-end gap-2 border-t border-line pt-4">
              <Button variant="secondary" onClick={() => setEditor(null)}>Cancel</Button>
              <Button onClick={save} disabled={!editor.name || !editor.content.trim() || (editor.mode === "create" && !editor.description.trim())}>Save skill</Button>
            </div>
          </div>
        )}
      </Dialog>
    </>
  );
}
