"use client";
import { useResource } from "@/hooks/use-resource";
import { get, type Model, type ModelRoute } from "@/lib/api";

/** Models + orchestrator routes for <select>s. Value format: "<providerId>::<model>" ("::<route>" for routes). */
export function useModelChoices() {
  const models = useResource(() => get<Model[]>("/api/models"), [], ["provider."]);
  const routes = useResource(() => get<ModelRoute[]>("/api/routes"), []);
  return { models: models.data ?? [], routes: (routes.data ?? []).filter((r) => r.enabled) };
}

export function ModelOptions({ models, routes }: { models: Model[]; routes: ModelRoute[] }) {
  const local = models.filter((m) => !m.is_cloud);
  const cloud = models.filter((m) => m.is_cloud);
  return (
    <>
      <optgroup label="Smart router">
        <option value="::auto">auto · picks per request (private stays local)</option>
      </optgroup>
      {routes.length > 0 && (
        <optgroup label="Orchestrator routes">
          {routes.map((r) => <option key={`r${r.id}`} value={`::${r.name}`}>{r.name} · {r.strategy === "fallback" ? "fallback" : "round robin"}</option>)}
        </optgroup>
      )}
      {local.length > 0 && (
        <optgroup label="Local models">
          {local.map((m) => <option key={m.id} value={`${m.provider_id}::${m.name}`}>{m.name} · {m.provider_name}</option>)}
        </optgroup>
      )}
      {cloud.length > 0 && (
        <optgroup label="Cloud models (data leaves this device)">
          {cloud.map((m) => <option key={m.id} value={`${m.provider_id}::${m.name}`}>{m.name} · {m.provider_name}</option>)}
        </optgroup>
      )}
    </>
  );
}

export function splitChoice(value: string): { provider_id: number | null; model_name: string | null } {
  const [pid, ...name] = value.split("::");
  return { provider_id: pid ? Number(pid) : null, model_name: name.join("::") || null };
}
