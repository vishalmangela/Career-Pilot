import { expect, test, vi } from "vitest";
import { fakeFetch, json, labelAsMock } from "@/test/server";
import { connectService } from "./quick-connect";

labelAsMock();

function serve(ok: boolean) {
  const f = fakeFetch((c) => {
    if (c.method === "GET" && c.path === "/api/speech/engines") return json({ engines: [] });
    if (c.method === "GET" && c.path === "/api/agents") return json([{ key: "a", engine: "hybrid", use_model: false }, { key: "b", engine: "hybrid", use_model: true }, { key: "c", engine: "deterministic", use_model: false }]);
    if (c.method === "GET") return json([{ id: "p1", name: "OpenAI" }]);
    if (c.path.endsWith("/test")) return json({ ok });
    return json({ id: "x1" });
  });
  vi.stubGlobal("fetch", f.fetch);
  return f;
}

test("one key sets up answers, listening and the agents, and repeating it reuses the provider", async () => {
  const f = serve(true);
  await connectService("openai", "synthetic", "m", 2, false);
  expect(f.of("POST", "/api/providers")).toHaveLength(0);
  expect(f.of("PATCH", "/api/providers/p1")[0]!.body).toMatchObject({ secret_ref_id: "x1", model: "m", budget_daily: 2, enabled: true });
  expect(f.of("POST", /providers\/.*\/destination$/)[0]!.body).toEqual({ approved: true, sensitive: false });
  expect(f.of("POST", "/api/speech/engines")[0]!.body).toMatchObject({ kind: "whisper", secret_ref_id: "x1" });
  expect(f.of("PATCH", /\/agents\//).map((c) => c.path)).toEqual(["/api/agents/a"]);
});

test("a refused key switches nothing else on", async () => {
  const f = serve(false);
  expect((await connectService("openai", "wrong", "m", 2, true)).ok).toBe(false);
  expect(f.of("POST", "/api/speech/engines")).toHaveLength(0);
  expect(f.of("PATCH", /\/agents\//)).toHaveLength(0);
});
