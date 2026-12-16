"use client";
import { Trash2, UserPlus } from "lucide-react";
import { useState } from "react";
import { useCurrentUser } from "@/components/shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Field, Input } from "@/components/ui/form";
import { ErrorNote, PageHeader, Table } from "@/components/ui/misc";
import { useResource } from "@/hooks/use-resource";
import { del, get, post, type User } from "@/lib/api";
import { timeAgo } from "@/lib/utils";

export default function AccountPage() {
  const me = useCurrentUser();
  const users = useResource(() => (me?.is_admin ? get<User[]>("/api/auth/users") : Promise.resolve([] as User[])), [me?.id]);
  const [pw, setPw] = useState({ current_password: "", new_password: "" });
  const [nu, setNu] = useState({ username: "", password: "", display_name: "", is_admin: false });
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr(null); setMsg(null);
    try { await fn(); setMsg(ok); users.reload(); } catch (e) { setErr((e as Error).message); }
  };

  return (
    <>
      <PageHeader title="Account" description="Your login, and (for admins) the other accounts on this hub. Each account owns its own APIs." />
      <ErrorNote className="mb-4">{err}</ErrorNote>
      {msg && <p className="mb-4 text-sm text-ok">{msg}</p>}
      <div className="grid gap-6 xl:grid-cols-2">
        <Card>
          <CardHeader title={me?.display_name || me?.username || "You"} description={`@${me?.username}${me?.is_admin ? " · admin" : ""}`} />
          <CardBody className="space-y-4">
            <Field label="Current password"><Input type="password" autoComplete="current-password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} /></Field>
            <Field label="New password" hint="At least 8 characters. Other sessions are signed out."><Input type="password" autoComplete="new-password" value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} /></Field>
            <Button disabled={!pw.current_password || pw.new_password.length < 8}
              onClick={() => run(async () => { await post("/api/auth/password", pw); setPw({ current_password: "", new_password: "" }); }, "Password changed.")}>
              Change password
            </Button>
          </CardBody>
        </Card>

        {me?.is_admin && (
          <Card>
            <CardHeader title="Accounts" description="People who can sign in to this hub. Non-admin accounts see only their own APIs." />
            <Table>
              <thead><tr><th>User</th><th>Role</th><th>Last login</th><th /></tr></thead>
              <tbody>
                {users.data?.map((u) => (
                  <tr key={u.id}>
                    <td><div className="font-medium">{u.display_name}</div><div className="text-xs text-faint">@{u.username}</div></td>
                    <td>{u.is_admin ? <Badge tone="accent">admin</Badge> : <Badge>member</Badge>}</td>
                    <td className="text-xs text-muted">{timeAgo(u.last_login_at)}</td>
                    <td className="text-right">{u.id !== me.id && (
                      <Button size="icon" variant="ghost" title="Delete account" onClick={() => run(() => del(`/api/auth/users/${u.id}`), `Deleted @${u.username}.`)}><Trash2 /></Button>
                    )}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <CardBody className="space-y-3 border-t border-line">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Username"><Input value={nu.username} onChange={(e) => setNu({ ...nu, username: e.target.value })} /></Field>
                <Field label="Name"><Input value={nu.display_name} onChange={(e) => setNu({ ...nu, display_name: e.target.value })} /></Field>
              </div>
              <Field label="Password"><Input type="password" autoComplete="new-password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} /></Field>
              <Checkbox checked={nu.is_admin} onChange={(v) => setNu({ ...nu, is_admin: v })}>Admin (sees every account&apos;s APIs and manages accounts)</Checkbox>
              <Button disabled={!nu.username || nu.password.length < 8}
                onClick={() => run(async () => { await post("/api/auth/users", nu); setNu({ username: "", password: "", display_name: "", is_admin: false }); }, "Account created.")}>
                <UserPlus />Add account
              </Button>
            </CardBody>
          </Card>
        )}
      </div>
    </>
  );
}
