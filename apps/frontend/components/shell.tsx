"use client";
import { Activity, BookOpen, Bot, Boxes, Brain, Database, GitBranch, GraduationCap, Rocket, KeyRound, LayoutDashboard, ListChecks, LogOut, MessagesSquare, Network, Plug, Settings, Sparkles, UserPlus, UserRound, Wrench } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApprovalsDock, usePendingApprovals } from "@/components/approvals";
import { get, post, UNAUTHORIZED_EVENT, type AuthStatus, type User } from "@/lib/api";
import { EventsProvider, useConnected } from "@/lib/events";
import { cn } from "@/lib/utils";

const NAV = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/chat", label: "AI Chat", icon: MessagesSquare },
  { href: "/connections", label: "Connections", icon: Plug },
  { href: "/models", label: "Models", icon: Boxes },
  { href: "/orchestrator", label: "Orchestrator", icon: GitBranch },
  { href: "/recruit", label: "Recruitment room", icon: UserPlus },
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/gateway", label: "My APIs", icon: KeyRound },
  { href: "/mind", label: "Local Mind", icon: Network },
  { href: "/knowledge", label: "Knowledge", icon: BookOpen },
  { href: "/training", label: "Training Center", icon: GraduationCap },
  { href: "/autopilot", label: "Autopilot", icon: Rocket },
  { href: "/skills", label: "Skills", icon: Sparkles },
  { href: "/tasks", label: "Tasks", icon: ListChecks },
  { href: "/memory", label: "Memory", icon: Brain },
  { href: "/tools", label: "Tools", icon: Wrench },
  { href: "/logs", label: "Activity Logs", icon: Activity },
  { href: "/data", label: "Data & Ledger", icon: Database },
  { href: "/settings", label: "Settings", icon: Settings },
];

const UserCtx = createContext<User | null>(null);
export const useCurrentUser = () => useContext(UserCtx);

function Sidebar({ onLogout }: { onLogout: () => void }) {
  const path = usePathname();
  const connected = useConnected();
  const user = useCurrentUser();
  const { data: approvals } = usePendingApprovals();
  return (
    <aside className="sticky top-0 flex h-screen w-56 shrink-0 flex-col border-r border-line bg-panel/60">
      <div className="flex items-center gap-2.5 px-5 py-5">
        <div className="grid size-7 place-items-center rounded-lg bg-accent text-accent-fg">
          <Brain className="size-4" />
        </div>
        <div>
          <div className="text-sm font-semibold leading-tight">Local AI Hub</div>
          <div className="text-[11px] text-faint">v0.2 · local-first</div>
        </div>
      </div>
      <nav className="flex-1 space-y-0.5 overflow-y-auto px-3">
        {NAV.map(({ href, label, icon: Icon }) => {
          const active = href === "/" ? path === "/" : path.startsWith(href);
          return (
            <Link key={href} href={href}
              className={cn("flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm transition-colors",
                active ? "bg-panel-2 text-fg" : "text-muted hover:bg-panel-2/60 hover:text-fg")}>
              <Icon className={cn("size-4", active && "text-accent")} />
              <span className="flex-1">{label}</span>
              {href === "/tasks" && !!approvals?.length && (
                <span className="rounded bg-warn/15 px-1.5 text-[11px] font-medium text-warn">{approvals.length}</span>
              )}
            </Link>
          );
        })}
      </nav>
      {user && (
        <div className="flex items-center gap-2 border-t border-line px-3 py-2.5">
          <Link href="/account" className="flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1 text-sm text-muted hover:bg-panel-2/60 hover:text-fg">
            <UserRound className="size-4 shrink-0" />
            <span className="truncate">{user.display_name || user.username}</span>
          </Link>
          <button onClick={onLogout} title="Log out" aria-label="Log out"
            className="cursor-pointer rounded-md p-1.5 text-faint hover:bg-panel-2/60 hover:text-fg"><LogOut className="size-4" /></button>
        </div>
      )}
      <div className="border-t border-line px-5 py-3 text-[11px] text-faint">
        <div className="flex items-center gap-2">
          <span className={cn("size-1.5 rounded-full", connected ? "bg-ok" : "bg-bad")} />
          {connected ? "Live updates connected" : "Backend unreachable"}
        </div>
      </div>
    </aside>
  );
}

/** Sends you to /login until an account exists and you are signed in. */
export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [offline, setOffline] = useState(false);

  const check = useCallback(async () => {
    try { setAuth(await get<AuthStatus>("/api/auth/status")); setOffline(false); } catch { setOffline(true); }
  }, []);

  useEffect(() => { check(); }, [check, path]);
  useEffect(() => {
    const on = () => check();
    window.addEventListener(UNAUTHORIZED_EVENT, on);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, on);
  }, [check]);

  const signedIn = !!auth && !auth.setup_required && auth.authenticated;
  const onLogin = path.startsWith("/login");
  useEffect(() => {
    if (!auth) return;
    if (!signedIn && !onLogin) router.replace("/login");
    if (signedIn && onLogin) router.replace("/");
  }, [auth, signedIn, onLogin, router]);

  if (onLogin) return <main className="min-h-screen">{children}</main>;
  if (!signedIn) {
    return (
      <div className="grid min-h-screen place-items-center text-sm text-muted">
        {offline ? "Can't reach the Local AI Hub backend on this computer. Is it running?" : "Loading…"}
      </div>
    );
  }

  const logout = async () => {
    try { await post("/api/auth/logout"); } finally { setAuth(null); router.replace("/login"); }
  };

  return (
    <UserCtx.Provider value={auth.user}>
      <EventsProvider>
        <div className="flex min-h-screen">
          <Sidebar onLogout={logout} />
          <main className="min-w-0 flex-1 px-8 py-7">{children}</main>
        </div>
        <ApprovalsDock />
      </EventsProvider>
    </UserCtx.Provider>
  );
}
