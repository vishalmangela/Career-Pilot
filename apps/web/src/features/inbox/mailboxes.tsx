"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet, useMe } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Evidence, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Section, Strip } from "@/components/ui/layout";
import { fmtDateTime, humanize, type Rec } from "@/lib/utils";

const PROVIDER_LABEL: Record<string, string> = { sandbox: "Sandbox mailbox (this machine only)", smtp_imap: "SMTP and IMAP", graph: "Microsoft 365", gmail: "Gmail" };

function SmtpDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const blank = { address: "", smtp_host: "", smtp_port: "587", smtp_tls: "starttls", imap_host: "", imap_port: "993", username: "", password: "" };
  const [f, setF] = useState(blank);
  const save = useAct(
    () => api.post("/mail/accounts/smtp", { address: f.address, smtp_host: f.smtp_host, smtp_port: Number(f.smtp_port) || 587, smtp_tls: f.smtp_tls, imap_host: f.imap_host || null, imap_port: Number(f.imap_port) || 993, username: f.username, password: f.password }),
    {
      success: "Mailbox connected. It is marked untested until a real send succeeds.",
      onDone: () => {
        setF(blank);
        onOpenChange(false);
      },
    },
  );
  const setAddress = (address: string) =>
    setF((v) => ({ ...v, address, username: address, ...(/@(gmail|googlemail)\.com$/i.test(address) ? { smtp_host: "smtp.gmail.com", imap_host: "imap.gmail.com" } : {}) }));
  const set = (k: keyof typeof blank) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF({ ...f, [k]: e.target.value });
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Connect a mailbox with SMTP and IMAP"
      description="The password is stored encrypted and is never shown again or written to logs. For Gmail, enter your address and an app password from your Google Account; the servers fill in by themselves. Mail of the last 14 days and new mail in the inbox is read."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} onClick={() => save.mutate()} disabled={!f.address || !f.smtp_host || !f.username || !f.password}>
            Connect mailbox
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Email address" className="sm:col-span-2">{(p) => <Input {...p} type="email" value={f.address} onChange={(e) => setAddress(e.target.value)} autoComplete="off" />}</Field>
        <Field label="Outgoing server (SMTP)">{(p) => <Input {...p} value={f.smtp_host} onChange={set("smtp_host")} />}</Field>
        <Field label="Port">{(p) => <Input {...p} inputMode="numeric" value={f.smtp_port} onChange={set("smtp_port")} />}</Field>
        <Field label="Encryption">
          {(p) => (
            <Select {...p} value={f.smtp_tls} onChange={set("smtp_tls")}>
              <option value="starttls">STARTTLS</option>
              <option value="tls">TLS</option>
            </Select>
          )}
        </Field>
        <span />
        <Field label="Incoming server (IMAP)" optional>{(p) => <Input {...p} value={f.imap_host} onChange={set("imap_host")} />}</Field>
        <Field label="Port">{(p) => <Input {...p} inputMode="numeric" value={f.imap_port} onChange={set("imap_port")} />}</Field>
        <Field label="User name">{(p) => <Input {...p} value={f.username} onChange={set("username")} autoComplete="off" />}</Field>
        <Field label="Password">{(p) => <Input {...p} type="password" value={f.password} onChange={set("password")} autoComplete="new-password" />}</Field>
      </div>
    </Dialog>
  );
}

export function Mailboxes() {
  const me = useMe();
  const q = useGet<Rec[]>("/mail/accounts");
  const [smtp, setSmtp] = useState(false);
  const [address, setAddress] = useState("");
  const [oauthAddress, setOauthAddress] = useState("");
  const [oauthProvider, setOauthProvider] = useState("graph");
  const sandbox = useAct(() => api.post("/mail/accounts/sandbox", { address }), { success: "Sandbox mailbox connected. Mail sent through it stays on this machine.", onDone: () => setAddress("") });
  const oauth = useAct(() => api.post<Rec>("/mail/oauth/start", { provider: oauthProvider, address: oauthAddress }), {
    onDone: (r) => {
      if (typeof r.authorize_url === "string") window.location.assign(r.authorize_url);
    },
  });
  const remove = useAct((id: string) => api.del("/mail/accounts/{account_id}", { path: { account_id: id } }), { success: "Mailbox disconnected." });
  const sandboxMode = me.data?.environment.external_actions === "sandbox";
  return (
    <Section title="Mailboxes" lead="The mailboxes that messages are sent from and replies are read from.">
      <QueryState query={q} what="Mailboxes" empty={<p className="mb-4 text-sm text-ink-2">No mailbox is connected. Drafts can be written, but nothing can be sent.</p>}>
        {(rows) => (
          <ul className="mb-4 flex flex-col gap-2" data-testid="mail-accounts">
            {rows.map((a) => (
              <Strip as="li" key={a.id} tone={a.status === "connected" ? "terrain" : "caution"}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="font-semibold break-all">{a.address}</p>
                    <p className="flex flex-wrap items-center gap-2 text-sm text-ink-2">
                      {PROVIDER_LABEL[a.provider] ?? humanize(a.provider)} <Status value={a.status} /> <Evidence label={a.verification} /> {a.can_send ? "Can send" : "Read only"}. Last checked {fmtDateTime(a.last_sync_at, "never")}
                    </p>
                    {a.last_error ? <p className="text-sm text-alert">Last error: {a.last_error}</p> : null}
                  </div>
                  <ConfirmButton label="Disconnect" confirmLabel="Disconnect mailbox" explain="Stored credentials for this mailbox are deleted. Messages already received are kept." onConfirm={() => remove.mutate(a.id)} busy={remove.isPending} />
                </div>
              </Strip>
            ))}
          </ul>
        )}
      </QueryState>
      <div className="grid gap-4 lg:grid-cols-3">
        <form
          className="flex flex-col gap-3 rounded-md border border-rule bg-surface p-4"
          onSubmit={(e) => {
            e.preventDefault();
            sandbox.mutate();
          }}
        >
          <h3 className="text-base">Sandbox mailbox</h3>
          <p className="text-sm text-ink-2">For trying the product. Mail goes to a sink on this machine and reaches nobody.</p>
          {!sandboxMode ? <Notice tone="caution">External actions are not in sandbox mode on this installation, so a sandbox mailbox may be refused.</Notice> : null}
          <Field label="Address to use">{(p) => <Input {...p} type="email" value={address} onChange={(e) => setAddress(e.target.value)} required autoComplete="off" data-testid="sandbox-address" />}</Field>
          <Button type="submit" busy={sandbox.isPending} data-testid="sandbox-connect">
            Connect sandbox mailbox
          </Button>
        </form>
        <form
          className="flex flex-col gap-3 rounded-md border border-rule bg-surface p-4"
          onSubmit={(e) => {
            e.preventDefault();
            oauth.mutate();
          }}
        >
          <h3 className="text-base">Microsoft 365 or Gmail</h3>
          <p className="text-sm text-ink-2">You sign in on the provider&apos;s own page. This product never sees your password. Needs an OAuth client configured on this installation.</p>
          <Field label="Provider">
            {(p) => (
              <Select {...p} value={oauthProvider} onChange={(e) => setOauthProvider(e.target.value)}>
                <option value="graph">Microsoft 365</option>
                <option value="gmail">Gmail</option>
              </Select>
            )}
          </Field>
          <Field label="Mailbox address">{(p) => <Input {...p} type="email" value={oauthAddress} onChange={(e) => setOauthAddress(e.target.value)} required autoComplete="off" />}</Field>
          <Button type="submit" busy={oauth.isPending} data-testid="oauth-connect">
            Continue to sign in
          </Button>
        </form>
        <div className="flex flex-col gap-3 rounded-md border border-rule bg-surface p-4">
          <h3 className="text-base">Any other mailbox</h3>
          <p className="text-sm text-ink-2">Connect with SMTP for sending and IMAP for reading replies.</p>
          <Button onClick={() => setSmtp(true)} className="mt-auto" data-testid="smtp-connect">
            Enter server details
          </Button>
        </div>
      </div>
      <SmtpDialog open={smtp} onOpenChange={setSmtp} />
    </Section>
  );
}
