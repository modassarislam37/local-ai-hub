"use client";
import { Brain, LogIn, UserPlus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/form";
import { ErrorNote } from "@/components/ui/misc";
import { get, post, type AuthStatus } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [form, setForm] = useState({ display_name: "", username: "", password: "", confirm: "" });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    get<AuthStatus>("/api/auth/status").then(setStatus).catch((e) => setErr((e as Error).message));
  }, []);

  const setup = status?.setup_required;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    if (setup && form.password !== form.confirm) { setErr("The passwords don't match."); return; }
    setBusy(true);
    try {
      await post(setup ? "/api/auth/setup" : "/api/auth/login",
        { username: form.username, password: form.password, ...(setup ? { display_name: form.display_name } : {}) });
      router.replace("/");
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };

  return (
    <div className="grid min-h-screen place-items-center px-4">
      <form onSubmit={submit} className="w-full max-w-sm space-y-5 rounded-xl border border-line bg-panel p-6 shadow-2xl">
        <div className="flex items-center gap-3">
          <div className="grid size-9 place-items-center rounded-lg bg-accent text-accent-fg"><Brain className="size-5" /></div>
          <div>
            <h1 className="text-base font-semibold">{setup ? "Create your account" : "Sign in"}</h1>
            <p className="text-xs text-muted">Local AI Hub</p>
          </div>
        </div>
        {setup && (
          <p className="text-xs text-muted">
            This is the owner account for this hub. Once it exists, the hub asks for a login, and each API you
            create belongs to an account.
          </p>
        )}
        {setup && (
          <Field label="Your name"><Input value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} autoComplete="name" /></Field>
        )}
        <Field label="Username"><Input required value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} autoComplete="username" autoFocus /></Field>
        <Field label="Password" hint={setup ? "At least 8 characters." : undefined}>
          <Input required type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete={setup ? "new-password" : "current-password"} />
        </Field>
        {setup && (
          <Field label="Confirm password"><Input required type="password" value={form.confirm} onChange={(e) => setForm({ ...form, confirm: e.target.value })} autoComplete="new-password" /></Field>
        )}
        <ErrorNote>{err}</ErrorNote>
        <Button type="submit" className="w-full" disabled={busy || !status}>
          {setup ? <UserPlus /> : <LogIn />}{setup ? "Create account" : "Sign in"}
        </Button>
      </form>
    </div>
  );
}
