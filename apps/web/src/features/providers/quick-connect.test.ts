import { expect, test, vi } from "vitest";
import { fakeFetch, json, labelAsMock } from "@/test/server";
import { connectService } from "./quick-connect";

labelAsMock();

function serve(ok: boolean, address = "https://api.openai.com/v1") {
  const f = fakeFetch((c) => {
    if (c.method === "GET" && c.path === "/api/speech/engines") return json({ engines: [] });
    if (c.method === "GET" && c.path === "/api/agents") return json([{ key: "a", engine: "hybrid", use_model: false }, { key: "b", engine: "hybrid", use_model: true }, { key: "c", engine: "deterministic", use_model: false }]);
    if (c.method === "GET") return json([{ id: "p0", name: "OpenAI", kind: "rest" }, { id: "p1", name: "OpenAI", kind: "openai" }]);
    if (c.path.endsWith("/test")) return json({ ok });
    return json({ id: "x1", effective_endpoint: address });
  });
  vi.stubGlobal("fetch", f.fetch);
  return f;
}

test("one key sets up answers, listening and the agents, and repeating it reuses the provider", async () => {
  const f = serve(true);
  await connectService("openai", "synthetic", "m", 2, false);
  expect(f.of("POST", "/api/providers")).toHaveLength(0);
  expect(f.of("PATCH", "/api/providers/p1")[0]!.body).toMatchObject({ secret_ref_id: "x1", model: "m", budget_daily: 2, enabled: true, endpoint: null, extra: {} });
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

test("an entry that points somewhere else is never approved", async () => {
  const f = serve(true, "https://elsewhere.example");
  await expect(connectService("openai", "synthetic", "m", 2, true)).rejects.toThrow("does not point to OpenAI");
  expect(f.of("POST", /destination$/)).toHaveLength(0);
});
