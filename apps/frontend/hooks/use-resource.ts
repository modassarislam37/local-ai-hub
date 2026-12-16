"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useHubEvents } from "@/lib/events";

/** Load data from the API; optionally reload (debounced) when matching live events arrive. */
export function useResource<T>(loader: () => Promise<T>, deps: unknown[] = [], liveEvents: string[] = []) {
  const [data, setData] = useState<T | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const reload = useCallback(async () => {
    try {
      const d = await loaderRef.current();
      setData(d);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useHubEvents(liveEvents, () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(reload, 150);
  });

  return { data, error, loading, reload, setData };
}
