"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { useGet } from "@/lib/api/hooks";
import { Tabs } from "@/components/ui/dialog";
import { QueryState, Status } from "@/components/ui/feedback";
import { PageHeader } from "@/components/ui/layout";
import { Library, Practice } from "@/features/interviews/library";
import { Notes } from "@/features/interviews/notes";
import { Overview } from "@/features/interviews/overview";
import { Feedback, StartSession } from "@/features/interviews/sessions";
import type { Rec } from "@/lib/utils";

const TABS = ["overview", "questions", "practice", "sessions", "feedback", "notes"];

export default function WorkspacePage() {
  const { applicationId } = useParams<{ applicationId: string }>();
  const [tab, setTab] = useState("overview");
  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get("tab");
    if (t && TABS.includes(t)) setTab(t);
  }, []);
  const q = useGet<Rec>("/applications/{application_id}/workspace", { path: { application_id: applicationId } });
  return (
    <QueryState query={q} what="This workspace" lines={8}>
      {(ws) => (
        <div data-testid="workspace">
          <p className="mb-2 text-sm">
            <Link href="/interviews">Interview calendar and coach</Link>
          </p>
          <PageHeader
            title={`Prepare: ${ws.job.title}`}
            lead={
              <>
                {ws.job.employer}
                {ws.job.location ? `, ${ws.job.location}` : ""}. <Link href={`/applications/${ws.application_id}`}>Open the application</Link>
              </>
            }
            actions={<Status value={ws.status} className="px-2 py-1 text-sm" />}
          />
          <Tabs
            label="Workspace sections"
            value={tab}
            onValueChange={setTab}
            tabs={[
              { value: "overview", label: "Overview", content: <Overview ws={ws} /> },
              { value: "questions", label: "Question library", count: ws.library_status?.total ?? null, content: <Library appId={ws.application_id} status={ws.library_status ?? {}} /> },
              { value: "practice", label: "Practice", content: <Practice appId={ws.application_id} /> },
              { value: "sessions", label: "Sessions", content: <StartSession appId={ws.application_id} platforms={(ws.platforms ?? {}) as Record<string, Rec>} /> },
              { value: "feedback", label: "Feedback", content: <Feedback appId={ws.application_id} /> },
              { value: "notes", label: "Notes and presentation", content: <Notes ws={ws} /> },
            ]}
          />
        </div>
      )}
    </QueryState>
  );
}
