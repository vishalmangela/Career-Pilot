"use client";

import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useToast } from "@/components/ui/toast";
import { api, ApiError, type GetPath, type ReqOpts } from "./client";

export type QueryOpts = { enabled?: boolean; refetchInterval?: number | false; staleTime?: number };

export function keyFor(path: string, opts?: ReqOpts): unknown[] {
  return [path, opts?.path ?? null, opts?.query ?? null];
}

/** GET with caching. `path` is the OpenAPI template, values for `{name}` parts go in `opts.path`. */
export function useGet<T = unknown>(path: GetPath, opts?: ReqOpts, q: QueryOpts = {}): UseQueryResult<T, ApiError> {
  return useQuery<T, ApiError>({
    queryKey: keyFor(path, opts),
    queryFn: ({ signal }) => api.get<T>(path, { ...opts, signal }),
    enabled: q.enabled ?? true,
    refetchInterval: q.refetchInterval ?? false,
    staleTime: q.staleTime,
  });
}

export function describeError(e: unknown): { title: string; detail?: string; reference?: string } {
  if (e instanceof ApiError) {
    let detail: string | undefined;
    if (Array.isArray(e.detail)) {
      detail = (e.detail as Array<{ field?: string; message?: string }>)
        .map((d) => [d.field, d.message].filter(Boolean).join(": "))
        .filter(Boolean)
        .join("; ");
    } else if (e.detail && typeof e.detail === "object") {
      const d = e.detail as Record<string, unknown>;
      const parts = Object.entries(d)
        .filter(([, v]) => typeof v === "string" || typeof v === "number" || (Array.isArray(v) && v.every((x) => typeof x === "string")))
        .map(([k, v]) => `${k.replace(/_/g, " ")}: ${Array.isArray(v) ? v.join(", ") : v}`);
      detail = parts.length ? parts.join("; ") : undefined;
    }
    return { title: e.message, detail, reference: e.correlationId };
  }
  return { title: e instanceof Error ? e.message : "Something went wrong." };
}

/** One sentence for an inline notice: what went wrong and, when the API says, the detail. */
export function problemText(e: unknown): string {
  const d = describeError(e);
  return [d.title, d.detail].filter(Boolean).join(" ");
}

type ActOpts<TRes, TArgs> = {
  /** message shown when the action succeeded */
  success?: string | ((res: TRes, args: TArgs) => string | null);
  onDone?: (res: TRes, args: TArgs) => void;
  /** set to false when the action changes nothing other queries show */
  invalidate?: boolean;
  /** handle the error yourself (return true) instead of the default toast */
  onError?: (e: unknown) => boolean | void;
};

/**
 * A change request. After it succeeds every cached query is refetched: the API decides what a change
 * affects (caps, approvals, timelines), so the client does not guess.
 */
export function useAct<TArgs = void, TRes = unknown>(fn: (args: TArgs) => Promise<TRes>, opts: ActOpts<TRes, TArgs> = {}) {
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation<TRes, unknown, TArgs>({
    mutationFn: fn,
    onSuccess: (res, args) => {
      if (opts.invalidate !== false) void qc.invalidateQueries();
      const msg = typeof opts.success === "function" ? opts.success(res, args) : opts.success;
      if (msg) toast.show({ tone: "ok", title: msg });
      opts.onDone?.(res, args);
    },
    onError: (e) => {
      if (opts.onError?.(e)) return;
      const d = describeError(e);
      toast.show({ tone: "error", title: d.title, detail: d.detail, reference: d.reference });
    },
  });
}

export type Me = {
  user: { id: string; email: string; full_name: string; mfa_enabled: boolean; sso_provider: string | null; last_login_at: string | null };
  role: string;
  csrf_token: string;
  account: { id: string; name: string; local_only: boolean; emergency_stop: boolean; retention_days: number | null };
  environment: { external_actions: string; env: string };
};

/** Whether this installation lets visitors create an account. Unknown (undefined data) until the API answered. */
export function useRegistration() {
  return useQuery<{ open: boolean }, ApiError>({
    queryKey: ["/auth/registration"],
    queryFn: ({ signal }) => api.get<{ open: boolean }>("/auth/registration", { signal }),
    staleTime: 60_000,
    retry: false,
  });
}

/** The signed-in user. Also hands the CSRF token to the client. */
export function useMe(enabled = true) {
  return useQuery<Me, ApiError>({
    queryKey: ["/auth/me"],
    queryFn: async ({ signal }) => {
      const me = await api.get<Me>("/auth/me", { signal });
      api.setCsrf(me.csrf_token);
      return me;
    },
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

/** Fetches a file from the API and saves it under the name the server gave it. */
export function useDownload() {
  const toast = useToast();
  return useMutation<void, unknown, { path: GetPath; opts?: ReqOpts; name?: string }>({
    mutationFn: async ({ path, opts, name }) => {
      const { saveBlob } = await import("./client");
      const file = await api.download(path, opts, name ?? "download");
      saveBlob(file.blob, file.filename);
    },
    onError: (e) => {
      const d = describeError(e);
      toast.show({ tone: "error", title: `The file could not be downloaded. ${d.title}`, reference: d.reference });
    },
  });
}
