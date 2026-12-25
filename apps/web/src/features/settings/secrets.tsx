"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Section, Strip } from "@/components/ui/layout";
import { fmtDateTime, type Rec } from "@/lib/utils";

const BACKEND_TEXT: Record<string, string> = { vault: "Encrypted in the database", env: "Environment variable on the server", file: "File on the server" };

function SecretDialog({ existing, onClose }: { existing: Rec | null; onClose: () => void }) {
  const [name, setName] = useState(String(existing?.name ?? ""));
  const [how, setHow] = useState<"value" | "env" | "file">("value");
  const [value, setValue] = useState("");
  const save = useAct(() => api.put("/secrets", { name: name.trim(), [how]: value }), { success: existing ? "Secret replaced. The old value can no longer be used." : "Secret stored.", onDone: onClose });
  const nameOk = /^[A-Za-z0-9][A-Za-z0-9 ._-]*$/.test(name.trim());
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={existing ? `Replace "${existing.name}"` : "Add a secret"}
      description="A secret is used by reference: a provider or mailbox points at its name. The value is never shown again, logged or sent to the browser."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} disabled={!nameOk || !value.trim()} onClick={() => save.mutate()} data-testid="secret-save">
            {existing ? "Replace value" : "Store secret"}
          </Button>
        </>
      }
    >
      <div className="grid gap-4">
        <Field label="Name" hint="Letters, digits, spaces, dots, dashes and underscores." error={name && !nameOk ? "Start with a letter or digit; use only letters, digits, spaces, dots, dashes and underscores." : null}>
          {(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} disabled={Boolean(existing)} autoComplete="off" data-testid="secret-name" />}
        </Field>
        <Field label="Where the value is kept">
          {(p) => (
            <Select
              {...p}
              value={how}
              onChange={(e) => {
                setHow(e.target.value as "value" | "env" | "file");
                setValue("");
              }}
              data-testid="secret-how"
            >
              <option value="value">Encrypted in the database (type it here once)</option>
              <option value="env">An environment variable on the server (give its name)</option>
              <option value="file">A file on the server (give its path)</option>
            </Select>
          )}
        </Field>
        {how === "value" ? (
          <Field label="Value" hint="Stored encrypted. It cannot be read back, only replaced.">
            {(p) => <Input {...p} type="password" value={value} onChange={(e) => setValue(e.target.value)} maxLength={8000} autoComplete="off" data-testid="secret-value" />}
          </Field>
        ) : (
          <Field label={how === "env" ? "Variable name" : "File path"} hint={how === "env" ? "Only variables the operator has released to this account can be used." : "Only files in the operator's secrets directory can be used."}>
            {(p) => <Input {...p} value={value} onChange={(e) => setValue(e.target.value)} maxLength={400} autoComplete="off" data-testid="secret-locator" />}
          </Field>
        )}
      </div>
    </Dialog>
  );
}

export function Secrets({ admin }: { admin: boolean }) {
  const q = useGet<Rec[]>("/secrets");
  const [editing, setEditing] = useState<Rec | "new" | null>(null);
  const remove = useAct((id: string) => api.del("/secrets/{secret_id}", { path: { secret_id: id } }), { success: "Secret removed. Anything pointing at it stops working." });
  return (
    <Section
      title="Secrets"
      className="mt-0"
      lead="Provider keys and mailbox credentials. Only names and where each value is kept are listed here; values are never returned by the server."
      actions={
        admin ? (
          <Button variant="primary" onClick={() => setEditing("new")} data-testid="secret-add">
            Add a secret
          </Button>
        ) : null
      }
    >
      <QueryState query={q} what="Secrets" empty={<EmptyState title="No secret stored">Add one before configuring a provider that needs a key.</EmptyState>}>
        {(rows) => (
          <ul className="flex flex-col gap-2" data-testid="secrets">
            {rows.map((s) => (
              <Strip as="li" key={s.id} data-testid="secret-row">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="flex flex-wrap items-center gap-2 font-semibold">
                      {s.name}
                      <Badge>{BACKEND_TEXT[s.backend] ?? s.backend}</Badge>
                    </p>
                    <p className="text-sm break-all text-ink-2">
                      {s.locator ? `Reads ${s.locator}. ` : ""}
                      Version {s.key_version}. Added {fmtDateTime(s.created_at)}
                      {s.rotated_at ? `, last replaced ${fmtDateTime(s.rotated_at)}` : ", never replaced"}.
                    </p>
                  </div>
                  {admin ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <Button size="sm" onClick={() => setEditing(s)} data-testid="secret-rotate">
                        Replace value
                      </Button>
                      <ConfirmButton label="Remove" confirmLabel="Remove secret" explain={`Remove "${s.name}"? Providers and mailboxes that use it stop working.`} onConfirm={() => remove.mutate(String(s.id))} busy={remove.isPending && remove.variables === s.id} testId="secret-remove" />
                    </div>
                  ) : null}
                </div>
              </Strip>
            ))}
          </ul>
        )}
      </QueryState>
      <Notice tone="neutral" className="mt-4">
        Replace a secret here after rotating the key at its provider. The installation&apos;s master key is rotated by the operator, see the deployment guide.
      </Notice>
      {editing ? <SecretDialog existing={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
    </Section>
  );
}
