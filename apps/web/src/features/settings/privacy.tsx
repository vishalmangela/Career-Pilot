"use client";

import { useEffect, useState } from "react";
import { api, saveBlob } from "@/lib/api/client";
import { describeError, useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice, QueryState } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Meter, Section } from "@/components/ui/layout";
import { useToast } from "@/components/ui/toast";
import { fmtBytes, fmtNumber, humanize, type Rec } from "@/lib/utils";

const PHRASE = "DELETE MY ACCOUNT";

function Storage() {
  const q = useGet<Rec>("/privacy/storage");
  return (
    <Section title="Storage" className="mt-0" lead="Uploaded and generated documents, encrypted on this installation's private volume.">
      <QueryState query={q} what="Storage use" lines={2}>
        {(d) => (
          <div className="max-w-xl" data-testid="storage">
            <p className="mb-1 text-sm">
              <span className="num">{fmtBytes(d.used_bytes)}</span> of <span className="num">{fmtBytes(d.quota_bytes)}</span> used ({fmtNumber(d.used_pct, 1)}%).
            </p>
            <Meter value={Number(d.used_bytes)} max={Number(d.quota_bytes)} label="Storage used" tone={d.used_pct >= 90 ? "alert" : "airway"} />
          </div>
        )}
      </QueryState>
    </Section>
  );
}

function Export() {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      const file = await api.postDownload("/privacy/export", undefined, undefined, "careerpilot-export.zip");
      saveBlob(file.blob, file.filename);
      toast.show({ tone: "ok", title: "Your export was downloaded." });
    } catch (e) {
      const d = describeError(e);
      toast.show({ tone: "error", title: `The export could not be made. ${d.title}`, reference: d.reference });
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section title="Export your data" lead="One ZIP with every record that is yours as JSON, every document you uploaded or generated, and a manifest with a checksum for each. Credentials, token hashes and other members' data are left out.">
      <Button onClick={() => void run()} busy={busy} data-testid="privacy-export">
        Download my data
      </Button>
      <p className="mt-2 text-xs text-ink-2">Limited to a few exports per hour. The file is built on request and not kept on the server.</p>
    </Section>
  );
}

function Retention({ admin }: { admin: boolean }) {
  const account = useGet<Rec>("/account");
  const [days, setDays] = useState("");
  const [result, setResult] = useState<Rec | null>(null);
  useEffect(() => {
    if (account.data?.retention_days) setDays(String(account.data.retention_days));
  }, [account.data?.retention_days]);
  const n = Number(days);
  const valid = Number.isInteger(n) && n >= 30 && n <= 3650;
  const save = useAct(() => api.patch("/account", { retention_days: n }), { success: "Retention period saved." });
  const sweep = useAct(() => api.post<Rec>("/privacy/retention/run"), { success: "Retention applied.", onDone: setResult });
  return (
    <Section
      title="Retention"
      lead="Interview audio and transcripts are not kept at all unless you switch history on for a session, and then only until the expiry you chose. Finished run records, old notifications and expired history are removed after the period below. Audit entries are kept and only counted."
    >
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <Field label="Keep operational records for (days)" hint="Between 30 and 3650." error={days && !valid ? "Enter a whole number between 30 and 3650." : null} className="w-72">
          {(p) => <Input {...p} inputMode="numeric" value={days} onChange={(e) => setDays(e.target.value)} disabled={!admin} data-testid="retention-days" />}
        </Field>
        {admin ? (
          <>
            <Button type="submit" busy={save.isPending} disabled={!valid || n === account.data?.retention_days} data-testid="retention-save">
              Save
            </Button>
            <Button onClick={() => sweep.mutate()} busy={sweep.isPending} data-testid="retention-run">
              Apply retention now
            </Button>
          </>
        ) : null}
      </form>
      {!admin ? <p className="mt-2 text-sm text-ink-2">Only an owner or admin can change retention.</p> : null}
      {result ? (
        <p className="mt-3 text-sm" data-testid="retention-result">
          Removed: {Object.entries(result).filter(([k]) => k !== "audit_events_past_retention").map(([k, v]) => `${fmtNumber(Number(v))} ${humanize(k).toLowerCase()}`).join(", ")}. Audit entries past the period (kept): {fmtNumber(Number(result.audit_events_past_retention ?? 0))}.
        </p>
      ) : null}
    </Section>
  );
}

function DeleteAccount() {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState<Rec | null>(null);
  const del = useAct(() => api.post<Rec>("/privacy/delete-account", { password, confirm }), {
    invalidate: false,
    onDone: (r) => {
      setDone(r);
      window.setTimeout(() => window.location.assign("/login"), 6000);
    },
  });
  if (done) {
    return (
      <Section title="Delete my account">
        <Notice tone="terrain" title="Your account was deleted">
          <span data-testid="delete-result">
            {fmtNumber(Object.values((done.rows_by_table ?? {}) as Record<string, number>).reduce((a, b) => a + Number(b), 0))} records and {fmtNumber(Number(done.files_removed ?? 0))} files were removed
            {done.tenant_deleted ? ", and the account itself, because you were its last member" : ""}. You are being signed out.
          </span>
        </Notice>
      </Section>
    );
  }
  return (
    <Section title="Delete my account" lead="Removes your profile, documents, applications, mail records, interview material and everything derived from them, including search indexes. This cannot be undone and there is no grace period. Export your data first if you want a copy.">
      {!open ? (
        <Button variant="danger" onClick={() => setOpen(true)} data-testid="delete-open">
          Delete my account
        </Button>
      ) : (
        <form
          className="grid max-w-md gap-3 rounded-md border border-alert bg-surface p-4"
          onSubmit={(e) => {
            e.preventDefault();
            del.mutate();
          }}
        >
          <Field label="Password">{(p) => <Input {...p} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} data-testid="delete-password" />}</Field>
          <Field label={`Type ${PHRASE} to confirm`}>{(p) => <Input {...p} value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" data-testid="delete-confirm" />}</Field>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="stop" busy={del.isPending} disabled={!password || confirm !== PHRASE} data-testid="delete-submit">
              Delete everything now
            </Button>
            <Button
              variant="ghost"
              onClick={() => {
                setOpen(false);
                setPassword("");
                setConfirm("");
              }}
            >
              Keep my account
            </Button>
          </div>
          <p className="text-xs text-ink-2">An access token cannot do this; it needs you, signed in, with your password.</p>
        </form>
      )}
    </Section>
  );
}

export function Privacy({ admin }: { admin: boolean }) {
  return (
    <>
      <Storage />
      <Export />
      <Retention admin={admin} />
      <DeleteAccount />
    </>
  );
}
