import { useCallback, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "@/lib/api/client";
import { problemText, useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Badge, EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { InterviewPanel } from "@/features/panel/panel";
import { fmtDateTime, humanize, type Rec } from "@/lib/utils";
import {
  cleanAddress, clearToken, globalShortcuts, inShell, loadToken, nativeFetch, onGlobalShortcut, rememberAddress, rememberedAddress, runPanelAction,
  saveToken, setAlwaysOnTop, type GlobalShortcut,
} from "./bridge";

type Connection = { address: string; name: string; email: string };

const MODE_TEXT: Record<string, string> = { typed: "Typed questions", live: "Live coaching", mock: "Mock interview" };

/** Shown in every state of the window: what this window is, and that it is not hidden from anything. */
function VisibilityNote() {
  return (
    <p className="rounded-sm border border-rule bg-sunken/60 px-2 py-1 text-xs text-ink-2" data-testid="visibility-note">
      This is an ordinary window. If you share your screen or this window, other people see it. It does not hide from screen sharing or recording.
    </p>
  );
}

function Connect({ onConnected }: { onConnected: (c: Connection) => void }) {
  const [address, setAddress] = useState(() => rememberedAddress() || (inShell() ? "http://127.0.0.1:4101" : ""));
  const [token, setToken] = useState("");
  const [remember, setRemember] = useState(true);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const connect = useCallback(
    async (rawAddress: string, rawToken: string, store: boolean) => {
      const a = cleanAddress(rawAddress);
      if (!a.ok) return setProblem(a.why);
      const value = rawToken.trim();
      if (!value) return setProblem("Paste the access token.");
      setBusy(true);
      setProblem(null);
      api.configure({ baseUrl: a.value, token: value, fetch: nativeFetch() });
      try {
        const me = await api.get<{ user: { full_name: string; email: string } }>("/auth/me");
        rememberAddress(a.value);
        if (store) setNote(await saveToken(a.value, value));
        onConnected({ address: a.value, name: me.user.full_name, email: me.user.email });
      } catch (e) {
        api.setToken(null);
        if (e instanceof ApiError && e.status === 401) {
          await clearToken(a.value);
          setProblem("The API did not accept this token. It may have been revoked or have expired. Create a new one in the web app under Settings, Security.");
        } else setProblem(problemText(e));
      } finally {
        setBusy(false);
      }
    },
    [onConnected],
  );

  // inside the shell: a token stored for this address signs in without asking again
  useEffect(() => {
    if (!inShell()) return;
    const a = cleanAddress(rememberedAddress());
    if (!a.ok || !a.value) return;
    let stale = false;
    void loadToken(a.value).then((stored) => {
      if (stored && !stale) void connect(a.value, stored, false);
    });
    return () => {
      stale = true;
    };
  }, [connect]);

  return (
    <main className="mx-auto flex min-h-dvh max-w-xl flex-col gap-4 p-5" data-testid="connect-screen">
      <header>
        <h1 className="text-2xl">CareerPilot companion</h1>
        <p className="text-ink-2">The interview panel in its own window. It needs the address of your CareerPilot API and an access token.</p>
      </header>
      <VisibilityNote />
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void connect(address, token, remember);
        }}
      >
        <Field label="API address" hint={inShell() ? "Where your CareerPilot API answers, for example http://127.0.0.1:4101." : "Leave empty to use the address this page was opened from."} optional={!inShell()}>
          {(p) => <Input {...p} value={address} onChange={(e) => setAddress(e.target.value)} inputMode="url" autoComplete="off" spellCheck={false} data-testid="connect-address" />}
        </Field>
        <Field label="Access token" hint='Create one in the web app: Settings, Security, Access tokens, kind "Desktop companion". It is shown once.'>
          {(p) => <Input {...p} type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" spellCheck={false} data-testid="connect-token" />}
        </Field>
        {inShell() ? (
          <Checkbox label="Keep me connected on this computer" hint="The token is kept in the operating system's credential store, not in a file of this app." checked={remember} onChange={(e) => setRemember(e.target.checked)} data-testid="connect-remember" />
        ) : (
          <p className="text-sm text-ink-2">In a browser tab the token is kept in memory only and is asked for again after a reload.</p>
        )}
        {problem ? (
          <Notice tone="alert" title="Could not connect">
            <span data-testid="connect-problem">{problem}</span>
          </Notice>
        ) : null}
        {note ? <Notice tone="caution">{note}</Notice> : null}
        <div>
          <Button type="submit" variant="primary" busy={busy} disabled={!token.trim()} data-testid="connect-submit">
            Connect
          </Button>
        </div>
      </form>
      <p className="text-sm text-ink-2">A token can read and prepare. It cannot approve an action, verify a fact or delete the account; those need you, signed in to the web app.</p>
    </main>
  );
}

function Picker({ onOpen }: { onOpen: (sessionId: string) => void }) {
  const apps = useGet<Rec[]>("/applications");
  const [appId, setAppId] = useState("");
  useEffect(() => {
    if (!appId && apps.data?.length) setAppId(String(apps.data[0].id));
  }, [appId, apps.data]);
  const sessions = useGet<Rec[]>("/applications/{application_id}/interview/sessions", { path: { application_id: appId }, query: { limit: 20 } }, { enabled: Boolean(appId) });
  const start = useAct(() => api.post<Rec>("/applications/{application_id}/interview/sessions", { mode: "typed" }, { path: { application_id: appId } }), {
    onDone: (s) => onOpen(String(s.id)),
  });
  const usable = (sessions.data ?? []).filter((s) => s.mode !== "mock");
  return (
    <section className="flex flex-col gap-4" aria-label="Choose a session" data-testid="session-picker">
      <QueryState query={apps} what="Your applications" empty={<EmptyState title="No application yet">Start an application in the web app first; the panel answers for one role at a time.</EmptyState>}>
        {(rows) => (
          <>
            <Field label="Application">
              {(p) => (
                <Select {...p} value={appId} onChange={(e) => setAppId(e.target.value)} data-testid="picker-application">
                  {rows.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.title}, {a.employer}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="primary" onClick={() => start.mutate()} busy={start.isPending} disabled={!appId} data-testid="picker-start">
                Start a typed session
              </Button>
              <span className="text-sm text-ink-2">Live coaching needs your consent for each meeting, so it is started in the web app and then opened here.</span>
            </div>
            {appId ? (
              <QueryState query={sessions} what="Sessions" lines={3} isEmpty={() => usable.length === 0} empty={<p className="text-sm text-ink-2">No earlier session for this application.</p>}>
                {() => (
                  <ul className="flex flex-col gap-2" data-testid="picker-sessions">
                    {usable.map((s) => (
                      <li key={s.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-rule bg-surface px-3 py-2" data-testid="picker-session">
                        <span className="min-w-0 text-sm">
                          <span className="font-semibold">{MODE_TEXT[s.mode] ?? humanize(s.mode)}</span> <Status value={s.status} /> <span className="text-ink-2">started {fmtDateTime(s.started_at)}</span>
                        </span>
                        <Button size="sm" onClick={() => onOpen(String(s.id))} data-testid="picker-open">
                          {s.status === "ended" ? "View" : "Open"}
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </QueryState>
            ) : null}
          </>
        )}
      </QueryState>
    </section>
  );
}

function GlobalShortcutList({ items }: { items: GlobalShortcut[] }) {
  if (!inShell()) {
    return (
      <p className="text-sm text-ink-2" data-testid="global-shortcuts-absent">
        Global shortcuts exist only in the installed Windows companion. In a browser tab, use the shortcuts listed in the panel while this tab has focus.
      </p>
    );
  }
  if (items.length === 0) return <p className="text-sm text-ink-2">No global shortcut is registered.</p>;
  return (
    <table className="w-full text-left text-sm" data-testid="global-shortcuts">
      <tbody>
        {items.map((s) => (
          <tr key={s.action} className="border-b border-rule last:border-0">
            <th scope="row" className="py-1 pr-4 font-semibold whitespace-nowrap">
              {s.keys}
            </th>
            <td className="py-1">
              {s.does} {s.registered ? null : <Badge tone="caution">Not available: another program uses this combination</Badge>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Workspace({ conn, initialSession, onDisconnect }: { conn: Connection; initialSession: string | null; onDisconnect: () => void }) {
  const [sessionId, setSessionId] = useState<string | null>(initialSession);
  const [onTop, setOnTop] = useState(false);
  const shortcuts = useQuery({ queryKey: ["companion", "global-shortcuts"], queryFn: globalShortcuts, staleTime: Infinity });
  const session = useGet<Rec>("/interview/sessions/{session_id}", { path: { session_id: sessionId ?? "" } }, { enabled: Boolean(sessionId) });
  const apps = useGet<Rec[]>("/applications", undefined, { enabled: Boolean(sessionId) });
  const app = (apps.data ?? []).find((a) => a.id === session.data?.application_id);

  useEffect(() => onGlobalShortcut(runPanelAction), []);

  return (
    <main className="mx-auto flex min-h-dvh max-w-3xl flex-col gap-3 p-4" data-testid="companion" data-shell={inShell() ? "tauri" : "browser"}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 className="text-lg">CareerPilot companion</h1>
          <p className="text-xs break-all text-ink-2" data-testid="companion-account">
            {conn.name}, {conn.address || window.location.origin}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {sessionId ? (
            <Button size="sm" onClick={() => setSessionId(null)} data-testid="companion-change">
              Change session
            </Button>
          ) : null}
          <Button size="sm" variant="ghost" onClick={onDisconnect} data-testid="companion-disconnect">
            Disconnect
          </Button>
        </div>
      </header>
      <VisibilityNote />
      {sessionId ? (
        session.data?.mode === "mock" ? (
          <Notice tone="caution" title="Mock interviews run in the web app">
            Open this session in the web app, or choose a typed or live session here.
          </Notice>
        ) : (
          <InterviewPanel
            sessionId={sessionId}
            compact
            header={
              <p className="text-sm font-semibold" data-testid="companion-role">
                {app ? `${app.title}, ${app.employer}` : "Interview session"}
              </p>
            }
          />
        )
      ) : (
        <Picker onOpen={setSessionId} />
      )}
      <details className="rounded-md border border-rule p-3 text-sm" data-testid="companion-window">
        <summary className="cursor-pointer font-semibold">Window and global shortcuts</summary>
        <div className="mt-2 flex flex-col gap-3">
          {inShell() ? (
            <Checkbox
              label="Keep this window above other windows"
              hint="Only its position changes. The window stays visible to screen sharing and recording like any other."
              checked={onTop}
              onChange={(e) => {
                const next = e.target.checked;
                void setAlwaysOnTop(next).then((ok) => setOnTop(ok ? next : false));
              }}
              data-testid="companion-on-top"
            />
          ) : null}
          <GlobalShortcutList items={shortcuts.data ?? []} />
        </div>
      </details>
    </main>
  );
}

export function App() {
  const qc = useQueryClient();
  const [conn, setConn] = useState<Connection | null>(null);
  const [initialSession] = useState<string | null>(() => {
    const s = new URLSearchParams(window.location.search).get("session");
    return s && /^[0-9a-f-]{36}$/i.test(s) ? s : null;
  });

  const disconnect = useCallback(() => {
    const address = conn?.address ?? "";
    api.setToken(null);
    qc.clear();
    setConn(null);
    void clearToken(address);
  }, [conn, qc]);

  // a token that stops working (revoked, expired) returns the window to the connection screen
  useEffect(() => {
    api.configure({
      onUnauthorized: () => {
        api.setToken(null);
        qc.clear();
        setConn(null);
      },
    });
  }, [qc]);

  if (!conn) return <Connect onConnected={setConn} />;
  return <Workspace conn={conn} initialSession={initialSession} onDisconnect={disconnect} />;
}

