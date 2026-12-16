"use client";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { wsUrl } from "./api";

export type HubEvent = { type: string; data: Record<string, unknown>; ts: string };
type Listener = (e: HubEvent) => void;

const Ctx = createContext<{ connected: boolean; subscribe: (fn: Listener) => () => void }>({
  connected: false,
  subscribe: () => () => {},
});

export function EventsProvider({ children }: { children: ReactNode }) {
  const [connected, setConnected] = useState(false);
  const listeners = useRef(new Set<Listener>());

  useEffect(() => {
    let ws: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout>;
    let closed = false;
    const connect = () => {
      ws = new WebSocket(wsUrl());
      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        setConnected(false);
        if (!closed) retry = setTimeout(connect, 2000);
      };
      ws.onmessage = (m) => {
        const e = JSON.parse(m.data) as HubEvent;
        if (e.type !== "ping") listeners.current.forEach((fn) => fn(e));
      };
    };
    connect();
    return () => {
      closed = true;
      clearTimeout(retry);
      ws?.close();
    };
  }, []);

  const subscribe = (fn: Listener) => {
    listeners.current.add(fn);
    return () => listeners.current.delete(fn);
  };
  return <Ctx.Provider value={{ connected, subscribe }}>{children}</Ctx.Provider>;
}

export function useConnected() {
  return useContext(Ctx).connected;
}

/** Call `fn` for live events whose type starts with one of `prefixes`. */
export function useHubEvents(prefixes: string[], fn: Listener) {
  const { subscribe } = useContext(Ctx);
  const ref = useRef(fn);
  ref.current = fn;
  const key = prefixes.join(",");
  useEffect(
    () => subscribe((e) => { if (prefixes.some((p) => e.type.startsWith(p))) ref.current(e); }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [subscribe, key],
  );
}
