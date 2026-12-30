"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Tabs } from "@/components/ui/dialog";
import { Notice } from "@/components/ui/feedback";
import { PageHeader, Stat } from "@/components/ui/layout";
import { CasesTab } from "@/features/profile/cases";
import { ConflictsTab } from "@/features/profile/conflicts";
import { DocumentsTab } from "@/features/profile/documents";
import { FactsTab } from "@/features/profile/facts";
import { PreferencesTab } from "@/features/profile/preferences";
import { fmtBytes, type Rec } from "@/lib/utils";

const TABS = ["facts", "documents", "conflicts", "cases", "preferences"];

export default function ProfilePage() {
  const [tab, setTab] = useState("facts");
  const [welcome, setWelcome] = useState(false);
  const summary = useGet<Rec>("/profile/summary");
  const draft = useAct(() => api.post<Rec>("/profile/onboarding-draft"), { success: (r) => `Draft created: ${(r.fact_ids as string[]).length} items. Review, edit and verify each one before it is used.` });

  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const t = p.get("tab");
    if (t && TABS.includes(t)) setTab(t);
    setWelcome(p.get("welcome") === "1");
  }, []);

  const s = summary.data;
  const total = s ? Object.values(s.facts_by_status as Record<string, number>).reduce((a, b) => a + b, 0) : 0;
  return (
    <>
      <PageHeader title="Profile and evidence" lead="Everything the product says about you comes from here. A fact is used only after you verify it, and it appears in documents only if you allow that." />

      {welcome || (s && total === 0) ? (
        <Notice
          className="mb-6"
          title="Start with your own documents"
          action={
            <>
            <Button variant="primary" onClick={() => setTab("documents")} data-testid="onboarding-upload">
              Upload my resume
            </Button>
            <Button onClick={() => draft.mutate()} busy={draft.isPending} data-testid="onboarding-draft">
              Create the optional starting draft
            </Button>
            </>
          }
        >
          Upload your resume under Documents and your profile is filled from it. If this installation provides a starting draft, you can create it instead: every item arrives unverified, you can edit or reject each one, and nothing from it is used until you verify it.
        </Notice>
      ) : null}

      {s ? (
        <div className="mb-6 grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3 lg:grid-cols-6" data-testid="profile-summary">
          <Stat label="Verified facts" value={s.facts_by_status.verified ?? 0} tone="terrain" />
          <Stat label="Need verification" value={s.facts_by_status.unverified ?? 0} tone={(s.facts_by_status.unverified ?? 0) > 0 ? "caution" : undefined} />
          <Stat label="May appear in documents" value={s.publishable_facts} />
          <Stat label="Open contradictions" value={s.open_conflicts} tone={s.open_conflicts > 0 ? "caution" : undefined} />
          <Stat label="Documents" value={s.documents} />
          <Stat label="Storage used" value={fmtBytes(s.storage_used_bytes)} note={`of ${fmtBytes(s.storage_quota_bytes)}`} />
        </div>
      ) : null}

      <Tabs
        label="Profile sections"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "facts", label: "Facts", count: s ? total : null, content: <FactsTab /> },
          { value: "documents", label: "Documents", count: s?.documents ?? null, content: <DocumentsTab /> },
          { value: "conflicts", label: "Contradictions", count: s?.open_conflicts ?? null, content: <ConflictsTab /> },
          { value: "cases", label: "Case library", content: <CasesTab /> },
          { value: "preferences", label: "Preferences", content: <PreferencesTab /> },
        ]}
      />
    </>
  );
}
