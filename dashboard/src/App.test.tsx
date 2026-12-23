import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";

const hog = { service: "users", fault: "cpu_saturation", detail: "0.6 CPU cores in use" };
const reading = { latency_p95_ms: 20, error_rate_5xx: 0, cpu_cores_used: 0.6, memory_rss_mb: 70, db_pool: { in_use: 0, max: 5 } };
let incident: Record<string, unknown>;
let sent: { path: string; token: string | undefined; body: unknown }[];
let refuse: string | null;

beforeEach(() => {
  sessionStorage.clear();
  sent = [];
  refuse = null;
  incident = {
    id: "a1", alert: "users: slow", agent: "baseline", status: "awaiting_approval", created_at: 1, outcome: null, decided_by: null,
    diagnosis: { root_cause_service: "users", fault_type: "cpu_saturation", summary: "CPU is high", confidence: 0.6 },
    proposal: { service: "users", action: "restart", reason: "CPU 0.6 cores" },
    evidence_checks: [{ t: 1, claim: "restart users", supported: true, signals: [hog] }],
    steps: [{ n: 1, t: 0.2, tool: "get_error_logs", args: { service: "users" }, ms: 3, result: { note: "<img src=x onerror=alert(1)>" } }],
  };
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      sent.push({ path, token: (init.headers as Record<string, string>)["X-Approver-Token"], body: JSON.parse(String(init.body)) });
      if (refuse) return new Response(JSON.stringify({ detail: refuse }), { status: 409 });
      incident = { ...incident, status: "resolved", outcome: "service healthy after the fix", decided_by: "jihan" };
      return Response.json(incident);
    }
    if (path === "/api/services") return Response.json({ services: { users: { health: { status: "up" }, metrics: reading, signals: [hog] } }, database: [] });
    return Response.json(path === "/api/incidents" ? [incident] : incident);
  }));
});
afterEach(cleanup);

async function ready() {
  render(<App />);
  const approve = await screen.findByRole("button", { name: "Approve restart" });
  return approve as HTMLButtonElement;
}

test("a fix can be approved only with a name and a token, and the result is shown", async () => {
  const approve = await ready();
  expect(approve.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Approver token"), { target: { value: "secret" } });
  expect(approve.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Your name"), { target: { value: "jihan" } });
  fireEvent.click(approve);
  await screen.findByText(/service healthy after the fix/);
  expect(sent).toEqual([{ path: "/api/incidents/a1/decision", token: "secret", body: { approve: true, by: "jihan" } }]);
  expect(screen.queryByRole("button", { name: "Approve restart" })).toBeNull();
});

test("a refused decision says why", async () => {
  refuse = "nothing to decide: this incident is applying";
  const approve = await ready();
  fireEvent.change(screen.getByLabelText("Approver token"), { target: { value: "secret" } });
  fireEvent.change(screen.getByLabelText("Your name"), { target: { value: "jihan" } });
  fireEvent.click(approve);
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(refuse));
});

test("text from the logs is shown as text, never as HTML", async () => {
  await ready();
  expect(document.querySelector("img")).toBeNull();
  expect(document.body.textContent).toContain("onerror=alert(1)");
});
