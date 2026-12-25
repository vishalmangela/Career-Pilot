"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { useTheme, type ThemeChoice } from "@/components/providers";
import { Button } from "@/components/ui/button";
import { Notice, QueryState } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { KeyValue, Section } from "@/components/ui/layout";
import { fmtDateTime, humanize, type Rec } from "@/lib/utils";

const MODE_TEXT: Record<string, string> = {
  sandbox: "Sandbox: only the bundled test services are contacted",
  disabled: "Disabled: nothing is contacted",
  live: "Live: real services are contacted",
};

function AccountForm({ account, admin }: { account: Rec; admin: boolean }) {
  const [name, setName] = useState(String(account.name ?? ""));
  const [localOnly, setLocalOnly] = useState(Boolean(account.local_only));
  useEffect(() => {
    setName(String(account.name ?? ""));
    setLocalOnly(Boolean(account.local_only));
  }, [account.name, account.local_only]);
  const save = useAct(() => api.patch("/account", { name: name.trim(), local_only: localOnly }), { success: "Account saved." });
  const dep = (account.deployment ?? {}) as Rec;
  const dirty = name.trim() !== account.name || localOnly !== Boolean(account.local_only);
  return (
    <>
      <Section title="Account" className="mt-0">
        <form
          className="grid max-w-2xl gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Field label="Account name">{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} disabled={!admin} data-testid="account-name-input" />}</Field>
          <Checkbox
            label="Local-only mode"
            hint="No candidate data leaves this machine: only local models, local embeddings and local speech recognition are used, and requests to any other destination are refused at the network boundary."
            checked={localOnly}
            onChange={(e) => setLocalOnly(e.target.checked)}
            disabled={!admin || Boolean(dep.local_only)}
            data-testid="account-local-only"
          />
          {dep.local_only ? <p className="text-sm text-ink-2">The whole installation is in local-only mode; this cannot be switched off per account.</p> : null}
          {admin ? (
            <div>
              <Button type="submit" variant="primary" busy={save.isPending} disabled={!dirty || !name.trim()} data-testid="account-save">
                Save account
              </Button>
            </div>
          ) : (
            <p className="text-sm text-ink-2">Only an owner or admin can change these.</p>
          )}
        </form>
      </Section>
      <Section title="This installation" lead="Set by the operator in the installation's environment. They cannot be changed from the product.">
        <KeyValue
          columns={3}
          items={[
            ["Applications and e-mail", <span key="e" data-testid="mode-external">{MODE_TEXT[dep.external_actions] ?? humanize(dep.external_actions)}</span>],
            ["Model calls", <span key="m" data-testid="mode-models">{MODE_TEXT[dep.model_calls] ?? humanize(dep.model_calls)}</span>],
            ["Local-only (effective)", account.effective_local_only ? "On" : "Off"],
            ["Account status", humanize(account.status)],
            ["Emergency stop", account.emergency_stop ? `On${account.emergency_stop_at ? ` since ${fmtDateTime(account.emergency_stop_at)}` : ""}` : "Off"],
            ["Account reference", <code key="s" className="text-xs">{account.slug}</code>],
          ]}
        />
        {dep.external_actions !== "live" ? (
          <Notice tone="neutral" className="mt-4">
            Nothing is sent to a real employer or mailbox in this mode. Results obtained here are labelled sandbox evidence, never live.
          </Notice>
        ) : null}
      </Section>
    </>
  );
}

function Appearance() {
  const theme = useTheme();
  return (
    <Section title="Appearance" lead="Kept on this device only.">
      <Field label="Theme" className="max-w-xs">
        {(p) => (
          <Select {...p} value={theme.choice} onChange={(e) => theme.setChoice(e.target.value as ThemeChoice)} data-testid="settings-theme">
            <option value="system">Match this device</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </Select>
        )}
      </Field>
      <p className="mt-2 text-sm text-ink-2">
        Target roles, locations, notice period, time zone and answer language are under <Link href="/profile?tab=preferences">Profile and evidence</Link>.
      </p>
    </Section>
  );
}

export function AccountSettings({ admin }: { admin: boolean }) {
  const account = useGet<Rec>("/account");
  return (
    <>
      <QueryState query={account} what="The account">
        {(d) => <AccountForm account={d} admin={admin} />}
      </QueryState>
      <Appearance />
    </>
  );
}
