"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, QueryState } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDate, humanize, type Rec } from "@/lib/utils";

const ROLES = ["owner", "admin", "member", "viewer"] as const;
const ROLE_TEXT: Record<string, string> = {
  owner: "Everything, including other owners",
  admin: "Settings, members, providers and policies",
  member: "Their own profile, applications and interviews",
  viewer: "Read only",
};

function AddMember({ owner, onClose }: { owner: boolean; onClose: () => void }) {
  const [f, setF] = useState({ email: "", full_name: "", password: "", role: "member" });
  const save = useAct(() => api.post("/account/members", { ...f, email: f.email.trim(), full_name: f.full_name.trim() }), { success: "Member added. Give them the password over a channel you trust; they should change it at first sign-in.", onDone: onClose });
  const ok = /.+@.+\..+/.test(f.email.trim()) && f.full_name.trim() && f.password.length >= 12;
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title="Add a member"
      description="A member has their own profile, documents and applications. Members never see each other's records."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} disabled={!ok} onClick={() => save.mutate()} data-testid="member-save">
            Add member
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Full name">{(p) => <Input {...p} value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} maxLength={200} autoComplete="off" data-testid="member-name" />}</Field>
        <Field label="E-mail">{(p) => <Input {...p} type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} autoComplete="off" data-testid="member-email" />}</Field>
        <Field label="First password" hint="At least 12 characters." error={f.password && f.password.length < 12 ? "Use at least 12 characters." : null}>
          {(p) => <Input {...p} type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} maxLength={200} autoComplete="new-password" data-testid="member-password" />}
        </Field>
        <Field label="Role" hint={ROLE_TEXT[f.role]}>
          {(p) => (
            <Select {...p} value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })} data-testid="member-role">
              {ROLES.filter((r) => owner || r !== "owner").map((r) => (
                <option key={r} value={r}>
                  {humanize(r)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
    </Dialog>
  );
}

export function Members({ admin, owner, myId }: { admin: boolean; owner: boolean; myId: string }) {
  const q = useGet<Rec[]>("/account/members");
  const [adding, setAdding] = useState(false);
  const setRole = useAct((a: { user_id: string; role: string }) => api.put("/account/members/{user_id}/role", { role: a.role }, { path: { user_id: a.user_id } }), { success: "Role changed." });
  return (
    <Section
      title="Members"
      className="mt-0"
      lead="People who can sign in to this account, and what each may do."
      actions={
        admin ? (
          <Button variant="primary" onClick={() => setAdding(true)} data-testid="member-add">
            Add a member
          </Button>
        ) : null
      }
    >
      <QueryState query={q} what="Members">
        {(rows) => (
          <DataTable
            testId="members"
            rows={rows}
            rowKey={(r) => String(r.user_id)}
            caption="Members of this account"
            searchLabel="Search members"
            columns={[
              {
                key: "name",
                header: "Member",
                value: (r) => `${r.full_name} ${r.email}`,
                cell: (r) => (
                  <>
                    <span className="font-semibold">{r.full_name}</span> {r.user_id === myId ? <Badge tone="airway">You</Badge> : null}
                    <span className="block text-xs break-all text-ink-2">{r.email}</span>
                  </>
                ),
              },
              {
                key: "role",
                header: "Role",
                value: (r) => r.role,
                cell: (r) =>
                  admin && r.user_id !== myId && (owner || r.role !== "owner") ? (
                    <Select aria-label={`Role of ${r.full_name}`} className="h-9 w-36 text-sm" value={r.role} onChange={(e) => setRole.mutate({ user_id: String(r.user_id), role: e.target.value })} disabled={setRole.isPending} data-testid="member-role-select">
                      {ROLES.filter((x) => owner || x !== "owner").map((x) => (
                        <option key={x} value={x}>
                          {humanize(x)}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <Badge>{humanize(r.role)}</Badge>
                  ),
              },
              { key: "can", header: "May", value: (r) => ROLE_TEXT[r.role], cell: (r) => <span className="text-sm text-ink-2">{ROLE_TEXT[r.role] ?? ""}</span>, wide: true },
              { key: "mfa", header: "Two-step sign-in", value: (r) => (r.mfa_enabled ? "on" : "off"), cell: (r) => <Badge tone={r.mfa_enabled ? "terrain" : "caution"}>{r.mfa_enabled ? "On" : "Off"}</Badge>, wide: true },
              { key: "joined", header: "Joined", value: (r) => r.joined_at, cell: (r) => fmtDate(r.joined_at), wide: true },
            ]}
          />
        )}
      </QueryState>
      {!admin ? <p className="mt-3 text-sm text-ink-2">Only an owner or admin can add members or change roles.</p> : null}
      {adding ? <AddMember owner={owner} onClose={() => setAdding(false)} /> : null}
    </Section>
  );
}
