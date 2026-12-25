"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet, useMe } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Badge, EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Section, Strip } from "@/components/ui/layout";
import { fmtDateTime, humanize, relTime, type Rec } from "@/lib/utils";

function Password() {
  const [f, setF] = useState({ current: "", next: "", again: "" });
  const save = useAct(() => api.post("/auth/password", { current: f.current, new: f.next }), {
    success: "Password changed. Other sessions stay signed in until you sign them out below.",
    onDone: () => setF({ current: "", next: "", again: "" }),
  });
  const mismatch = f.again !== "" && f.next !== f.again;
  const short = f.next !== "" && f.next.length < 12;
  return (
    <Section title="Password" className="mt-0">
      <form
        className="grid max-w-md gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <Field label="Current password">{(p) => <Input {...p} type="password" autoComplete="current-password" value={f.current} onChange={(e) => setF({ ...f, current: e.target.value })} data-testid="password-current" />}</Field>
        <Field label="New password" hint="At least 12 characters." error={short ? "Use at least 12 characters." : null}>
          {(p) => <Input {...p} type="password" autoComplete="new-password" value={f.next} onChange={(e) => setF({ ...f, next: e.target.value })} maxLength={200} data-testid="password-new" />}
        </Field>
        <Field label="New password again" error={mismatch ? "The two entries differ." : null}>
          {(p) => <Input {...p} type="password" autoComplete="new-password" value={f.again} onChange={(e) => setF({ ...f, again: e.target.value })} maxLength={200} data-testid="password-again" />}
        </Field>
        <div>
          <Button type="submit" variant="primary" busy={save.isPending} disabled={!f.current || f.next.length < 12 || f.next !== f.again} data-testid="password-save">
            Change password
          </Button>
        </div>
      </form>
    </Section>
  );
}

function Mfa({ enabled }: { enabled: boolean }) {
  const [setup, setSetup] = useState<Rec | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [off, setOff] = useState({ open: false, password: "", code: "" });
  const start = useAct(() => api.post<Rec>("/auth/mfa/setup"), { invalidate: false, onDone: setSetup });
  const enable = useAct(() => api.post<Rec>("/auth/mfa/enable", { code: code.trim() }), {
    success: "Two-step sign-in is on.",
    onDone: (r) => {
      setCodes((r.recovery_codes ?? []) as string[]);
      setSetup(null);
      setCode("");
    },
  });
  const disable = useAct(() => api.post("/auth/mfa/disable", { password: off.password, code: off.code.trim() }), {
    success: "Two-step sign-in is off.",
    onDone: () => setOff({ open: false, password: "", code: "" }),
  });
  return (
    <Section title="Two-step sign-in" lead="A code from an authenticator app is asked for at every sign-in, in addition to your password.">
      <p className="mb-3 flex flex-wrap items-center gap-2" data-testid="mfa-state">
        <Badge tone={enabled ? "terrain" : "caution"}>{enabled ? "On" : "Off"}</Badge>
        {enabled ? "Your account asks for a code at sign-in." : "Your account is protected by the password only."}
      </p>
      {codes ? (
        <Notice tone="caution" title="Recovery codes: save them now" className="mb-4">
          <p>Each code works once if you lose the authenticator. They are shown only this one time.</p>
          <ul className="mt-2 grid max-w-md grid-cols-2 gap-x-6 font-mono text-sm" data-testid="mfa-recovery-codes">
            {codes.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
          <Button size="sm" className="mt-2" onClick={() => setCodes(null)}>
            I have saved them
          </Button>
        </Notice>
      ) : null}
      {!enabled && !setup ? (
        <Button onClick={() => start.mutate()} busy={start.isPending} data-testid="mfa-setup">
          Set up two-step sign-in
        </Button>
      ) : null}
      {!enabled && setup ? (
        <form
          className="grid max-w-xl gap-3 rounded-md border border-rule bg-surface p-4"
          onSubmit={(e) => {
            e.preventDefault();
            enable.mutate();
          }}
        >
          <p className="text-sm">Add this key to your authenticator app (enter it by hand, or open the link on a device that has the app), then type the six-digit code it shows.</p>
          <p className="text-sm">
            Key: <code className="break-all" data-testid="mfa-secret">{setup.secret}</code>
          </p>
          <p className="text-sm break-all">
            Link: <a href={setup.otpauth_uri}>{String(setup.otpauth_uri).split("?")[0]}</a>
          </p>
          <Field label="Code from the app" className="max-w-40">{(p) => <Input {...p} inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} maxLength={20} data-testid="mfa-code" />}</Field>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="primary" busy={enable.isPending} disabled={code.trim().length < 6} data-testid="mfa-enable">
              Turn on
            </Button>
            <Button variant="ghost" onClick={() => setSetup(null)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : null}
      {enabled && !off.open ? (
        <Button onClick={() => setOff({ ...off, open: true })} data-testid="mfa-disable-open">
          Turn off two-step sign-in
        </Button>
      ) : null}
      {enabled && off.open ? (
        <form
          className="grid max-w-md gap-3 rounded-md border border-rule bg-surface p-4"
          onSubmit={(e) => {
            e.preventDefault();
            disable.mutate();
          }}
        >
          <Field label="Password">{(p) => <Input {...p} type="password" autoComplete="current-password" value={off.password} onChange={(e) => setOff({ ...off, password: e.target.value })} data-testid="mfa-disable-password" />}</Field>
          <Field label="Current code or a recovery code">{(p) => <Input {...p} autoComplete="one-time-code" value={off.code} onChange={(e) => setOff({ ...off, code: e.target.value })} maxLength={40} data-testid="mfa-disable-code" />}</Field>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="danger" busy={disable.isPending} disabled={!off.password || !off.code.trim()} data-testid="mfa-disable">
              Turn off
            </Button>
            <Button variant="ghost" onClick={() => setOff({ open: false, password: "", code: "" })}>
              Keep it on
            </Button>
          </div>
        </form>
      ) : null}
    </Section>
  );
}

function Sessions({ sessions, kind }: { sessions: Rec[]; kind: "web" | "token" }) {
  const revoke = useAct((id: string) => api.del("/auth/sessions/{session_id}", { path: { session_id: id } }), { success: kind === "web" ? "Session signed out." : "Token revoked." });
  return (
    <ul className="flex flex-col gap-2" data-testid={kind === "web" ? "sessions" : "tokens"}>
      {sessions.map((s) => (
        <Strip as="li" key={s.id} tone={s.current ? "airway" : "neutral"} data-testid={kind === "web" ? "session-row" : "token-row"}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="flex flex-wrap items-center gap-2 font-semibold">
                {kind === "web" ? (s.user_agent ? String(s.user_agent).slice(0, 80) : "Unknown browser") : s.label || "Unnamed token"}
                {s.current ? <Badge tone="airway">This session</Badge> : null}
                {kind === "token" ? <Badge>{s.kind === "desktop" ? "Desktop companion" : "API"}</Badge> : null}
              </p>
              <p className="text-sm text-ink-2">
                Created {fmtDateTime(s.created_at)}
                {s.ip ? ` from ${s.ip}` : ""}. Last used {relTime(s.last_seen_at)}. Expires {fmtDateTime(s.expires_at)}.
              </p>
            </div>
            {!s.current ? (
              <ConfirmButton
                label={kind === "web" ? "Sign out" : "Revoke"}
                confirmLabel={kind === "web" ? "Sign it out" : "Revoke token"}
                explain={kind === "web" ? "That browser will have to sign in again." : "Anything using this token stops working at once."}
                onConfirm={() => revoke.mutate(String(s.id))}
                busy={revoke.isPending && revoke.variables === s.id}
                testId={kind === "web" ? "session-revoke" : "token-revoke"}
              />
            ) : null}
          </div>
        </Strip>
      ))}
    </ul>
  );
}

function Tokens({ tokens, newToken, setNewToken }: { tokens: Rec[]; newToken: { token: string; label: string } | null; setNewToken: (t: { token: string; label: string } | null) => void }) {
  const [label, setLabel] = useState("");
  const [kind, setKind] = useState("desktop");
  const [copied, setCopied] = useState(false);
  const create = useAct(() => api.post<Rec>("/auth/tokens", { label: label.trim(), kind }), {
    success: "Token created. Copy it now; it is not shown again.",
    onDone: (r) => {
      setNewToken({ token: String(r.token), label: label.trim() });
      setLabel("");
      setCopied(false);
    },
  });
  return (
    <Section title="Access tokens" lead="For the Windows companion and for your own scripts. A token can read and prepare, but it can never approve an action, verify a fact or delete the account: those need you, signed in.">
      {newToken ? (
        <Notice tone="caution" title={`Token "${newToken.label}": copy it now`} className="mb-4">
          <code className="block text-sm break-all" data-testid="token-value">
            {newToken.token}
          </code>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button
              size="sm"
              onClick={() => {
                void navigator.clipboard?.writeText(newToken.token).then(() => setCopied(true));
              }}
              data-testid="token-copy"
            >
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setNewToken(null)} data-testid="token-dismiss">
              I have stored it
            </Button>
          </div>
          <p className="mt-2 text-xs">Only a hash is kept on the server, so it cannot be shown again. Revoke it below if it is ever exposed.</p>
        </Notice>
      ) : null}
      <form
        className="mb-4 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <Field label="What is it for" className="min-w-64 flex-1">{(p) => <Input {...p} value={label} onChange={(e) => setLabel(e.target.value)} maxLength={120} placeholder="Desktop companion on my laptop" data-testid="token-label" />}</Field>
        <Field label="Kind" className="w-52">
          {(p) => (
            <Select {...p} value={kind} onChange={(e) => setKind(e.target.value)} data-testid="token-kind">
              <option value="desktop">Desktop companion</option>
              <option value="api">API</option>
            </Select>
          )}
        </Field>
        <Button type="submit" busy={create.isPending} disabled={!label.trim()} data-testid="token-create">
          Create token
        </Button>
      </form>
      {tokens.length ? <Sessions sessions={tokens} kind="token" /> : <EmptyState title="No access token">Create one to connect the Windows companion.</EmptyState>}
    </Section>
  );
}

function Sso({ linked }: { linked: string | null }) {
  const providers = useGet<Rec[]>("/auth/sso/providers");
  const [password, setPassword] = useState("");
  const link = useAct((provider: string) => api.post<Rec>("/auth/sso/{provider}/link", undefined, { path: { provider } }), {
    invalidate: false,
    onDone: (r) => {
      if (r.authorization_url) window.location.assign(String(r.authorization_url));
    },
  });
  const unlink = useAct(() => api.post("/auth/sso/unlink", { password }), { success: "Identity unlinked. Sign in with your password from now on.", onDone: () => setPassword("") });
  const configured = (providers.data ?? []).filter((p) => p.configured);
  return (
    <Section title="Single sign-on" lead="Link a Microsoft or Google identity to sign in with it. Linking is started here, while signed in, and confirmed at the provider.">
      <QueryState query={providers} what="Sign-in providers" lines={2}>
        {() =>
          linked ? (
            <form
              className="flex flex-wrap items-end gap-3"
              onSubmit={(e) => {
                e.preventDefault();
                unlink.mutate();
              }}
            >
              <p className="w-full text-sm" data-testid="sso-linked">
                Linked to {humanize(linked)}.
              </p>
              <Field label="Password, to unlink" className="w-64">{(p) => <Input {...p} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>
              <Button type="submit" busy={unlink.isPending} disabled={!password} data-testid="sso-unlink">
                Unlink
              </Button>
            </form>
          ) : configured.length ? (
            <div className="flex flex-wrap gap-2">
              {configured.map((p) => (
                <Button key={p.provider} onClick={() => link.mutate(String(p.provider))} busy={link.isPending && link.variables === p.provider} data-testid={`sso-link-${p.provider}`}>
                  Link {humanize(p.provider)}
                </Button>
              ))}
            </div>
          ) : (
            <p className="text-sm text-ink-2" data-testid="sso-none">
              No sign-in provider is configured on this installation. The operator enables one in the installation&apos;s environment.
            </p>
          )
        }
      </QueryState>
    </Section>
  );
}

export function Security({ newToken, setNewToken }: { newToken: { token: string; label: string } | null; setNewToken: (t: { token: string; label: string } | null) => void }) {
  const me = useMe();
  const sessions = useGet<Rec[]>("/auth/sessions");
  const revokeAll = useAct(() => api.post<Rec>("/auth/sessions/revoke-all"), { success: (r) => `${r.revoked ?? 0} other session${r.revoked === 1 ? "" : "s"} and token${r.revoked === 1 ? "" : "s"} signed out.` });
  const web = (sessions.data ?? []).filter((s) => s.kind === "web" || s.kind === undefined);
  const tokens = (sessions.data ?? []).filter((s) => s.kind && s.kind !== "web");
  return (
    <>
      <Password />
      <Mfa enabled={Boolean(me.data?.user.mfa_enabled)} />
      <Section
        title="Where you are signed in"
        lead="Signing a session out takes effect at once."
        actions={
          <ConfirmButton label="Sign out everywhere else" confirmLabel="Sign them all out" explain="Every other browser and every access token stops working at once." onConfirm={() => revokeAll.mutate()} busy={revokeAll.isPending} testId="sessions-revoke-all" />
        }
      >
        <QueryState query={sessions} what="Your sessions">
          {() => <Sessions sessions={web} kind="web" />}
        </QueryState>
      </Section>
      <Tokens tokens={tokens} newToken={newToken} setNewToken={setNewToken} />
      <Sso linked={me.data?.user.sso_provider ?? null} />
    </>
  );
}
