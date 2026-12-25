/**
 * A stand-in for the API in unit tests: a `fetch` that records each call and answers from a handler.
 * Nothing leaves the process. Tests that use it label their result "mock".
 */
import { beforeEach, vi } from "vitest";

declare module "vitest" {
  interface TaskMeta {
    /** how the result was obtained; read by the evidence converter */
    evidence?: "mock" | "local";
  }
}

/** Call once at the top of a test file whose tests answer requests from a fake. */
export function labelAsMock(): void {
  beforeEach(({ task }) => {
    task.meta.evidence = "mock";
  });
}

export type Call = { method: string; path: string; search: string; headers: Record<string, string>; body: unknown; credentials?: RequestCredentials };
export type Handler = (call: Call) => Response | Promise<Response>;

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

/** The API's error envelope. */
export function problem(status: number, code: string, message: string, extra: Record<string, unknown> = {}, headers: Record<string, string> = {}): Response {
  return json({ error: { code, message, ...extra } }, status, headers);
}

export function sse(events: unknown[]): Response {
  return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""), { status: 200, headers: { "content-type": "text/event-stream" } });
}

/** A response whose body arrives in the given pieces, to test reading across chunk boundaries. */
export function chunked(pieces: string[], contentType = "text/event-stream"): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const p of pieces) controller.enqueue(encoder.encode(p));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "content-type": contentType } });
}

function lower(headers: HeadersInit | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  new Headers(headers).forEach((v, k) => {
    out[k.toLowerCase()] = v;
  });
  return out;
}

export function fakeFetch(handler: Handler) {
  const calls: Call[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://app.test");
    let body: unknown = init.body;
    if (typeof init.body === "string") {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    const call: Call = { method: init.method ?? "GET", path: url.pathname, search: url.search, headers: lower(init.headers), body, credentials: init.credentials };
    calls.push(call);
    return handler(call);
  });
  return { fetch: fn as unknown as typeof fetch, spy: fn, calls, of: (method: string, path: string | RegExp) => calls.filter((c) => c.method === method && (typeof path === "string" ? c.path === path : path.test(c.path))) };
}
