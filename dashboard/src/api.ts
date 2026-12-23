export type Status =
  | "investigating" | "awaiting_approval" | "applying" | "resolved" | "not_recovered" | "escalated"
  | "rejected" | "outdated" | "no_fault" | "needs_review" | "failed";

export interface Signal { service: string; fault: string; detail: string }
export interface Diagnosis { root_cause_service: string; fault_type: string; summary: string; confidence: number }

export interface Summary {
  id: string;
  alert: string;
  agent: string;
  status: Status;
  created_at: number;
  outcome: string | null;
  diagnosis: Diagnosis | null;
}

export interface Detail extends Summary {
  proposal: { service: string; action: string; reason: string } | null;
  decided_by: string | null;
  evidence_checks: { t: number; claim: string; supported: boolean; signals: Signal[] }[];
  steps: { n: number; t: number; tool: string; args: Record<string, unknown>; ms: number; result: unknown }[];
}

export interface Metrics {
  error_rate_5xx?: number;
  latency_p95_ms?: number | null;
  cpu_cores_used?: number;
  memory_rss_mb?: number;
  db_pool?: { in_use: number; max: number };
}

export interface Live {
  services: Record<string, { health: { status: string; version?: string }; metrics: Metrics; signals: Signal[] }>;
  database: Signal[];
}

async function request<T>(path: string, token?: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { ...(body === undefined ? {} : { "Content-Type": "application/json" }), ...(token ? { "X-Approver-Token": token } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : `The API answered ${res.status}`);
  return data as T;
}

export const api = {
  live: () => request<Live>("/services"),
  incidents: () => request<Summary[]>("/incidents"),
  incident: (id: string) => request<Detail>(`/incidents/${id}`),
  open: (alert: string, agent: string, token: string) => request<Summary>("/incidents", token, { alert, agent }),
  decide: (id: string, approve: boolean, by: string, token: string) =>
    request<Detail>(`/incidents/${id}/decision`, token, { approve, by }),
};
