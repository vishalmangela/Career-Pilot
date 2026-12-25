/**
 * Typed HTTP client for the CareerPilot API.
 *
 * Paths come from the generated OpenAPI types (`schema.d.ts`), so a path that does not exist is a compile
 * error. Two ways to authenticate:
 *  - the web app: the session cookie set by the API plus the CSRF token on every changing request;
 *  - the desktop companion: a bearer token created in Settings (no ambient cookie, so no CSRF token).
 */
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
type Method = "get" | "post" | "put" | "patch" | "delete";
type PathsWith<M extends Method> = {
  [P in keyof paths]: NonNullable<paths[P][M]> extends never ? never : P;
}[keyof paths];
type Strip<P> = P extends `/api${infer R}` ? R : never;

export type GetPath = Strip<PathsWith<"get">>;
export type PostPath = Strip<PathsWith<"post">>;
export type PutPath = Strip<PathsWith<"put">>;
export type PatchPath = Strip<PathsWith<"patch">>;
export type DeletePath = Strip<PathsWith<"delete">>;

export type ReqOpts = {
  /** values for the `{name}` parts of the path */
  path?: Record<string, string | number>;
  query?: Record<string, string | number | boolean | null | undefined | Array<string | number>>;
  signal?: AbortSignal;
  headers?: Record<string, string>;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public correlationId?: string,
    public detail?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export type ClientConfig = {
  /** origin of the API, without /api. Empty = same origin (the web app's proxy). */
  baseUrl?: string;
  /** bearer token (desktop companion). When set, cookies and CSRF are not used. */
  token?: string;
  fetch?: typeof fetch;
  onUnauthorized?: () => void;
};

export type StreamEvent = Record<string, unknown> & { type?: string };

function fillPath(template: string, values?: Record<string, string | number>): string {
  const out = template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const v = values?.[name];
    if (v === undefined || v === null || v === "") throw new Error(`missing path value "${name}" for ${template}`);
    return encodeURIComponent(String(v));
  });
  return out;
}

function queryString(query?: ReqOpts["query"]): string {
  if (!query) return "";
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => q.append(k, String(x)));
    else q.append(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

export function filenameFrom(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback;
  const star = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(disposition);
  if (star) {
    try {
      return decodeURIComponent(star[1].trim().replace(/^"|"$/g, ""));
    } catch {
      /* fall through to the plain form */
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  return plain ? plain[1].trim() : fallback;
}

export function createClient(config: ClientConfig = {}) {
  let csrf: string | null = null;
  let token = config.token ?? null;
  let fetcher = config.fetch;
  let onUnauthorized = config.onUnauthorized;
  const doFetch: typeof fetch = (...args) => (fetcher ?? globalThis.fetch)(...args);
  let base = (config.baseUrl ?? "").replace(/\/$/, "") + "/api";

  async function toError(res: Response): Promise<ApiError> {
    let code = "http_error";
    let message = `The request failed (${res.status}).`;
    let cid: string | undefined = res.headers.get("x-correlation-id") ?? undefined;
    let detail: unknown;
    try {
      const body = (await res.json()) as { error?: { code?: string; message?: string; correlation_id?: string; detail?: unknown } };
      if (body?.error) {
        code = body.error.code ?? code;
        message = body.error.message ?? message;
        cid = body.error.correlation_id ?? cid;
        detail = body.error.detail;
      }
    } catch {
      /* not JSON: keep the generic message */
    }
    return new ApiError(res.status, code, message, cid, detail);
  }

  async function send(method: string, template: string, opts: ReqOpts = {}, init: RequestInit = {}, retried = false): Promise<Response> {
    const url = base + fillPath(template, opts.path) + queryString(opts.query);
    const headers: Record<string, string> = { accept: "application/json", ...(opts.headers ?? {}) };
    const unsafe = method !== "GET" && method !== "HEAD";
    if (token) headers.authorization = `Bearer ${token}`;
    else if (unsafe && csrf) headers["x-csrf-token"] = csrf;
    let res: Response;
    try {
      res = await doFetch(url, { method, headers: { ...headers, ...(init.headers as Record<string, string> | undefined) }, body: init.body,
                                 credentials: token ? "omit" : "same-origin", signal: opts.signal, cache: "no-store" });
    } catch (e) {
      if ((e as Error)?.name === "AbortError") throw e;
      throw new ApiError(0, "network", "The server could not be reached. Check the connection and try again.");
    }
    if (res.ok) return res;
    const err = await toError(res);
    if (err.status === 403 && err.code === "csrf" && !token && !retried) {
      await refreshCsrf();
      return send(method, template, opts, init, true);
    }
    if (err.status === 401 && !template.startsWith("/auth/")) onUnauthorized?.();
    throw err;
  }

  async function refreshCsrf(): Promise<void> {
    const res = await doFetch(base + "/auth/me", { credentials: "same-origin", cache: "no-store", headers: { accept: "application/json" } });
    if (res.ok) csrf = ((await res.json()) as { csrf_token?: string }).csrf_token ?? null;
  }

  async function json<T>(method: string, template: string, body: unknown, opts?: ReqOpts): Promise<T> {
    const init: RequestInit = body === undefined ? {} : { body: JSON.stringify(body), headers: { "content-type": "application/json" } };
    const res = await send(method, template, opts, init);
    if (res.status === 204) return undefined as T;
    const ct = res.headers.get("content-type") ?? "";
    return (ct.includes("json") ? await res.json() : await res.text()) as T;
  }

  return {
    get csrf() {
      return csrf;
    },
    setCsrf(value: string | null) {
      csrf = value;
    },
    setToken(value: string | null) {
      token = value;
    },
    get hasToken() {
      return Boolean(token);
    },
    /** Re-point this client (the desktop companion sets the API address, its token and the native fetch). */
    configure(next: ClientConfig) {
      if (next.baseUrl !== undefined) base = next.baseUrl.replace(/\/$/, "") + "/api";
      if (next.fetch) fetcher = next.fetch;
      if (next.token !== undefined) token = next.token || null;
      if (next.onUnauthorized) onUnauthorized = next.onUnauthorized;
    },
    get baseUrl() {
      return base;
    },
    get: <T = unknown>(path: GetPath, opts?: ReqOpts) => json<T>("GET", path, undefined, opts),
    post: <T = unknown>(path: PostPath, body?: unknown, opts?: ReqOpts) => json<T>("POST", path, body, opts),
    put: <T = unknown>(path: PutPath, body?: unknown, opts?: ReqOpts) => json<T>("PUT", path, body, opts),
    patch: <T = unknown>(path: PatchPath, body?: unknown, opts?: ReqOpts) => json<T>("PATCH", path, body, opts),
    del: <T = unknown>(path: DeletePath, opts?: ReqOpts) => json<T>("DELETE", path, undefined, opts),

    /** multipart upload; the browser sets the boundary */
    async upload<T = unknown>(path: PostPath, form: FormData, opts?: ReqOpts): Promise<T> {
      const res = await send("POST", path, opts, { body: form });
      return (await res.json()) as T;
    },

    /** raw body (audio); returns parsed JSON */
    async sendBytes<T = unknown>(path: PostPath, body: Blob | ArrayBuffer, contentType: string, opts?: ReqOpts): Promise<T> {
      const res = await send("POST", path, opts, { body, headers: { "content-type": contentType } });
      return (await res.json()) as T;
    },

    async download(path: GetPath, opts?: ReqOpts, fallbackName = "download"): Promise<{ blob: Blob; filename: string; type: string }> {
      const res = await send("GET", path, { ...opts, headers: { accept: "*/*", ...(opts?.headers ?? {}) } });
      return { blob: await res.blob(), filename: filenameFrom(res.headers.get("content-disposition"), fallbackName),
               type: res.headers.get("content-type") ?? "application/octet-stream" };
    },

    /** POST that answers with a file (the data export). */
    async postDownload(path: PostPath, body?: unknown, opts?: ReqOpts, fallbackName = "download"): Promise<{ blob: Blob; filename: string; type: string }> {
      const init: RequestInit = body === undefined ? {} : { body: JSON.stringify(body), headers: { "content-type": "application/json" } };
      const res = await send("POST", path, { ...opts, headers: { accept: "*/*", ...(opts?.headers ?? {}) } }, init);
      return { blob: await res.blob(), filename: filenameFrom(res.headers.get("content-disposition"), fallbackName),
               type: res.headers.get("content-type") ?? "application/octet-stream" };
    },

    /**
     * POST that answers with server-sent events. `onEvent` is called for each event in order.
     * Abort with the signal to stop reading (the server stops generating when the connection closes).
     */
    async stream(path: PostPath, body: unknown, onEvent: (ev: StreamEvent) => void, opts?: ReqOpts): Promise<void> {
      const res = await send("POST", path, { ...opts, headers: { accept: "text/event-stream", ...(opts?.headers ?? {}) } },
                             { body: JSON.stringify(body), headers: { "content-type": "application/json" } });
      if (!res.body) return;
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let cut: number;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          for (const line of block.split("\n")) {
            if (line.startsWith("data: ")) {
              try {
                onEvent(JSON.parse(line.slice(6)) as StreamEvent);
              } catch {
                /* a malformed event is skipped, never shown */
              }
            }
          }
        }
      }
    },
  };
}

export type ApiClient = ReturnType<typeof createClient>;

/** The web app's client: same origin, cookie session. */
export const api = createClient({
  onUnauthorized: () => {
    if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login") && !window.location.pathname.startsWith("/register")) {
      const next = window.location.pathname + window.location.search;
      window.location.assign(`/login?next=${encodeURIComponent(next)}`);
    }
  },
});

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
