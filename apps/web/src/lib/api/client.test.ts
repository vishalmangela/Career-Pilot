import { describe, expect, test, vi } from "vitest";
import { ApiError, createClient, filenameFrom } from "./client";
import { chunked, fakeFetch, json, labelAsMock, problem } from "@/test/server";

labelAsMock();

describe("API client: addresses", () => {
  test("builds the address from the base, the path values and the query", async () => {
    const f = fakeFetch(() => json({ ok: true }));
    const client = createClient({ baseUrl: "http://api.test:4101/", fetch: f.fetch });
    await client.get("/applications/{application_id}/workspace", { path: { application_id: "a b/c" }, query: { view: "presentation", empty: "", none: null, missing: undefined, n: 0, flag: false, tag: ["x", "y"] } });
    expect(f.spy).toHaveBeenCalledTimes(1);
    expect(String(f.spy.mock.calls[0][0])).toBe("http://api.test:4101/api/applications/a%20b%2Fc/workspace?view=presentation&n=0&flag=false&tag=x&tag=y");
  });

  test("an empty base means this origin's /api", async () => {
    const f = fakeFetch(() => json([]));
    await createClient({ fetch: f.fetch }).get("/applications");
    expect(String(f.spy.mock.calls[0][0])).toBe("/api/applications");
  });

  test("refuses to send a request with a missing path value", async () => {
    const f = fakeFetch(() => json({}));
    const client = createClient({ fetch: f.fetch });
    await expect(client.get("/applications/{application_id}/workspace", { path: {} })).rejects.toThrow('missing path value "application_id"');
    expect(f.calls).toHaveLength(0);
  });

  test("configure re-points the client: address, token and fetch", async () => {
    const first = fakeFetch(() => json({}));
    const second = fakeFetch(() => json({}));
    const client = createClient({ fetch: first.fetch });
    client.configure({ baseUrl: "https://careerpilot.example", token: "tok", fetch: second.fetch });
    await client.get("/applications");
    expect(first.calls).toHaveLength(0);
    expect(String(second.spy.mock.calls[0][0])).toBe("https://careerpilot.example/api/applications");
    expect(second.calls[0].headers.authorization).toBe("Bearer tok");
    expect(client.hasToken).toBe(true);
    expect(client.baseUrl).toBe("https://careerpilot.example/api");
  });
});

describe("API client: cookie session and CSRF", () => {
  test("reads send the cookie and no CSRF header; changes send the CSRF token once it is known", async () => {
    const f = fakeFetch(() => json({}));
    const client = createClient({ fetch: f.fetch });
    await client.get("/applications");
    await client.post("/auth/tokens", { label: "x", kind: "api" });
    client.setCsrf("csrf-1");
    await client.post("/auth/tokens", { label: "x", kind: "api" });
    await client.get("/applications");
    expect(f.calls.map((c) => c.credentials)).toEqual(["same-origin", "same-origin", "same-origin", "same-origin"]);
    expect(f.calls.map((c) => c.headers["x-csrf-token"])).toEqual([undefined, undefined, "csrf-1", undefined]);
    expect(f.calls[1].headers["content-type"]).toBe("application/json");
    expect(f.calls[1].body).toEqual({ label: "x", kind: "api" });
    expect(f.calls.every((c) => c.headers.authorization === undefined)).toBe(true);
  });

  test("a refused CSRF token is refreshed from /auth/me and the request is repeated once", async () => {
    let posts = 0;
    const f = fakeFetch((c) => {
      if (c.path === "/api/auth/me") return json({ csrf_token: "fresh" });
      posts += 1;
      return posts === 1 ? problem(403, "csrf", "CSRF token missing or wrong") : json({ id: "t1" });
    });
    const client = createClient({ fetch: f.fetch });
    client.setCsrf("stale");
    await expect(client.post("/auth/tokens", { label: "x", kind: "api" })).resolves.toEqual({ id: "t1" });
    expect(f.calls.map((c) => `${c.method} ${c.path} ${c.headers["x-csrf-token"] ?? "-"}`)).toEqual(["POST /api/auth/tokens stale", "GET /api/auth/me -", "POST /api/auth/tokens fresh"]);
    expect(client.csrf).toBe("fresh");
  });

  test("a second CSRF refusal is reported, not retried for ever", async () => {
    const f = fakeFetch((c) => (c.path === "/api/auth/me" ? json({ csrf_token: "fresh" }) : problem(403, "csrf", "CSRF token missing or wrong")));
    const client = createClient({ fetch: f.fetch });
    await expect(client.post("/auth/tokens", {})).rejects.toMatchObject({ status: 403, code: "csrf" });
    expect(f.of("POST", "/api/auth/tokens")).toHaveLength(2);
  });
});

describe("API client: bearer token (desktop companion)", () => {
  test("sends the token, no cookie and no CSRF header", async () => {
    const f = fakeFetch(() => json({}));
    const client = createClient({ token: "desktop-token", fetch: f.fetch });
    client.setCsrf("ignored");
    await client.post("/auth/tokens", {});
    expect(f.calls[0].headers.authorization).toBe("Bearer desktop-token");
    expect(f.calls[0].headers["x-csrf-token"]).toBeUndefined();
    expect(f.calls[0].credentials).toBe("omit");
  });

  test("does not try the CSRF refresh, and stops sending the token once it is cleared", async () => {
    const f = fakeFetch(() => problem(403, "csrf", "no"));
    const client = createClient({ token: "t", fetch: f.fetch });
    await expect(client.post("/auth/tokens", {})).rejects.toMatchObject({ status: 403 });
    expect(f.calls).toHaveLength(1);
    client.setToken(null);
    expect(client.hasToken).toBe(false);
    await client.get("/applications").catch(() => undefined);
    expect(f.calls[1].headers.authorization).toBeUndefined();
  });
});

describe("API client: errors", () => {
  test("turns the API's error envelope into an ApiError with code, message, reference and detail", async () => {
    const f = fakeFetch(() => problem(422, "validation_failed", "Check the highlighted fields.", { correlation_id: "cid-body", detail: [{ field: "email", message: "not an address" }] }, { "x-correlation-id": "cid-header" }));
    const err = await createClient({ fetch: f.fetch }).get("/applications").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ name: "ApiError", status: 422, code: "validation_failed", message: "Check the highlighted fields.", correlationId: "cid-body", detail: [{ field: "email", message: "not an address" }] });
  });

  test("an answer that is not JSON keeps a generic message and the reference from the header", async () => {
    const f = fakeFetch(() => new Response("<html>Bad gateway</html>", { status: 502, headers: { "content-type": "text/html", "x-correlation-id": "cid-9" } }));
    const err = await createClient({ fetch: f.fetch }).get("/applications").catch((e: unknown) => e);
    expect(err).toMatchObject({ status: 502, code: "http_error", message: "The request failed (502).", correlationId: "cid-9" });
  });

  test("a request that never reaches the server is a network error with status 0", async () => {
    const fetch = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof globalThis.fetch;
    const err = await createClient({ fetch }).get("/applications").catch((e: unknown) => e);
    expect(err).toMatchObject({ name: "ApiError", status: 0, code: "network" });
    expect((err as ApiError).message).toMatch(/could not be reached/);
  });

  test("a cancelled request stays a cancellation, not an error to show", async () => {
    const fetch = vi.fn(async () => {
      throw new DOMException("The operation was aborted.", "AbortError");
    }) as unknown as typeof globalThis.fetch;
    const err = await createClient({ fetch }).get("/applications").catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(ApiError);
    expect((err as Error).name).toBe("AbortError");
  });

  test("401 tells the app the sign-in ended, except for the sign-in endpoints themselves", async () => {
    const onUnauthorized = vi.fn();
    const f = fakeFetch(() => problem(401, "unauthenticated", "Sign in to continue."));
    const client = createClient({ fetch: f.fetch, onUnauthorized });
    await expect(client.get("/applications")).rejects.toMatchObject({ status: 401, code: "unauthenticated" });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    await expect(client.get("/auth/me")).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  test("403 and 500 do not count as signed out", async () => {
    const onUnauthorized = vi.fn();
    const answers = [problem(403, "forbidden", "Not allowed."), problem(500, "internal", "Something failed.")];
    const f = fakeFetch(() => answers.shift() as Response);
    const client = createClient({ fetch: f.fetch, onUnauthorized });
    await expect(client.get("/applications")).rejects.toMatchObject({ status: 403, code: "forbidden" });
    await expect(client.get("/applications")).rejects.toMatchObject({ status: 500, code: "internal" });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });
});

describe("API client: answers", () => {
  test("204 is undefined, JSON is parsed, anything else is text", async () => {
    const answers = [new Response(null, { status: 204 }), json({ a: 1 }), new Response("plain", { status: 200, headers: { "content-type": "text/plain" } })];
    const f = fakeFetch(() => answers.shift() as Response);
    const client = createClient({ fetch: f.fetch });
    await expect(client.del("/auth/sessions/{session_id}", { path: { session_id: "s" } })).resolves.toBeUndefined();
    await expect(client.get("/applications")).resolves.toEqual({ a: 1 });
    await expect(client.get("/applications")).resolves.toBe("plain");
  });

  test("a download carries the file name and type the server sent", async () => {
    const f = fakeFetch(() => new Response("a,b\n1,2\n", { status: 200, headers: { "content-type": "text/csv; charset=utf-8", "content-disposition": 'attachment; filename="careerpilot_applications_20261225.csv"' } }));
    const out = await createClient({ fetch: f.fetch }).download("/reports/{report}/export", { path: { report: "applications" }, query: { format: "csv" } }, "export.csv");
    expect(out.filename).toBe("careerpilot_applications_20261225.csv");
    expect(out.type).toBe("text/csv; charset=utf-8");
    expect(out.blob.size).toBe(8);
    expect(f.calls[0].headers.accept).toBe("*/*");
    expect(f.calls[0].search).toBe("?format=csv");
  });

  test("a download without a file name uses the fallback; a posted download sends its body", async () => {
    const f = fakeFetch(() => new Response("PK", { status: 200, headers: { "content-type": "application/zip" } }));
    const out = await createClient({ fetch: f.fetch }).postDownload("/privacy/export", { include: "all" }, undefined, "my-data.zip");
    expect(out).toMatchObject({ filename: "my-data.zip", type: "application/zip" });
    expect(f.calls[0]).toMatchObject({ method: "POST", path: "/api/privacy/export", body: { include: "all" } });
  });

  test("a failed download is an ApiError, not an empty file", async () => {
    const f = fakeFetch(() => problem(404, "not_found", "No such report."));
    await expect(createClient({ fetch: f.fetch }).download("/reports/{report}/export", { path: { report: "nope" } })).rejects.toMatchObject({ status: 404, code: "not_found" });
  });
});

describe("API client: event streams", () => {
  test("delivers events in order, across chunk boundaries, and skips what is not an event", async () => {
    const f = fakeFetch(() =>
      chunked(['data: {"type":"talking_point","text":"one"}\n\nda', 'ta: {"type":"summary","text":"two"}\n\ndata: {broken json\n\n: keep-alive\n\nevent: x\ndata: {"type":"end"}\n\n', 'data: {"type":"never finished"}']),
    );
    const seen: unknown[] = [];
    await createClient({ fetch: f.fetch }).stream("/interview/sessions/{session_id}/answer/stream", { text: "q" }, (ev) => seen.push(ev), { path: { session_id: "s1" } });
    expect(seen).toEqual([{ type: "talking_point", text: "one" }, { type: "summary", text: "two" }, { type: "end" }]);
    expect(f.calls[0]).toMatchObject({ method: "POST", path: "/api/interview/sessions/s1/answer/stream", body: { text: "q" } });
    expect(f.calls[0].headers.accept).toBe("text/event-stream");
  });

  test("a refused stream is an ApiError and no event is delivered", async () => {
    const f = fakeFetch(() => problem(409, "session_paused", "The session is paused."));
    const onEvent = vi.fn();
    await expect(createClient({ fetch: f.fetch }).stream("/interview/sessions/{session_id}/answer/stream", {}, onEvent, { path: { session_id: "s1" } })).rejects.toMatchObject({ status: 409, code: "session_paused" });
    expect(onEvent).not.toHaveBeenCalled();
  });
});

describe("filenameFrom", () => {
  test.each([
    ['attachment; filename="report.pdf"', "report.pdf"],
    ["attachment; filename=report.xlsx", "report.xlsx"],
    ["attachment; filename*=UTF-8''r%C3%A9sum%C3%A9%20final.docx", "résumé final.docx"],
    ["attachment; filename=\"plain.csv\"; filename*=UTF-8''better%20name.csv", "better name.csv"],
    ["attachment; filename*=UTF-8''bad%E0%A4%A.csv; filename=\"fallback.csv\"", "fallback.csv"],
    ["inline", "default.bin"],
  ])("%s -> %s", (header, expected) => {
    expect(filenameFrom(header, "default.bin")).toBe(expected);
  });

  test("no header at all gives the fallback", () => {
    expect(filenameFrom(null, "default.bin")).toBe("default.bin");
  });
});
