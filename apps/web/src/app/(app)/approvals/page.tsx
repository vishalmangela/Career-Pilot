"use client";

import { useState } from "react";
import { useGet } from "@/lib/api/hooks";
import { EmptyState, QueryState } from "@/components/ui/feedback";
import { FilterSelect } from "@/components/ui/form";
import { PageHeader, Strip, Toolbar } from "@/components/ui/layout";
import { ApprovalCard } from "@/features/approvals/summary";
import { toneFor, type Rec } from "@/lib/utils";

const STATUSES = ["pending", "approved", "rejected", "consumed", "expired", "invalidated"];

export default function ApprovalsPage() {
  const [status, setStatus] = useState("pending");
  const q = useGet<Rec[]>("/approvals", { query: { status: status || undefined } });
  return (
    <>
      <PageHeader
        title="Approvals"
        lead="Each approval covers one exact action: this recipient, these files, this content. If any of them changes, the approval stops being valid and a new one is needed."
      />
      <Toolbar>
        <FilterSelect label="Show" value={status} onChange={setStatus} all={null} testId="approvals-status" options={STATUSES.map((s) => ({ value: s, label: s === "pending" ? "Waiting for you" : s === "consumed" ? "Approved and carried out" : s.charAt(0).toUpperCase() + s.slice(1) }))} />
      </Toolbar>
      <QueryState
        query={q}
        what="Approvals"
        empty={
          <EmptyState title={status === "pending" ? "Nothing is waiting for you" : "No approvals with this status"}>
            {status === "pending" ? "E-mails and applications stop here before they go out. You will also see a count in the top bar." : "Choose another status above."}
          </EmptyState>
        }
      >
        {(rows) => (
          <ul className="flex flex-col gap-3" data-testid="approvals-list">
            {rows.map((a) => (
              <Strip as="li" key={a.id} tone={a.status === "pending" ? "clearance" : toneFor(a.status)}>
                <ApprovalCard approval={a} />
              </Strip>
            ))}
          </ul>
        )}
      </QueryState>
    </>
  );
}
