"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useDownload, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Tabs } from "@/components/ui/dialog";
import { EmptyState, QueryState, Status } from "@/components/ui/feedback";
import { FilterSelect } from "@/components/ui/form";
import { PageHeader } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { Board } from "@/features/applications/board";
import { fmtDateTime, fmtNumber, humanize, type Rec } from "@/lib/utils";

export default function ApplicationsPage() {
  const [tab, setTab] = useState("board");
  const router = useRouter();
  useEffect(() => {
    // the assistant links to pending approvals as /applications?view=approvals
    if (new URLSearchParams(window.location.search).get("view") === "approvals") router.replace("/approvals");
  }, [router]);
  const [status, setStatus] = useState("");
  const kanban = useGet<Rec>("/applications/kanban");
  const list = useGet<Rec[]>("/applications", { query: { status: status || undefined } });
  const download = useDownload();
  const empty = (
    <EmptyState title="No applications yet" action={<LinkButton href="/jobs" variant="primary">Find postings</LinkButton>}>
      Start an application from a posting. Its documents, approvals and replies are tracked here.
    </EmptyState>
  );
  return (
    <>
      <PageHeader
        title="Applications"
        lead="Every application with its stage, the documents it was sent with and what happened since."
        actions={
          <>
            <Button onClick={() => download.mutate({ path: "/reports/{report}/export", opts: { path: { report: "applications" }, query: { format: "csv" } }, name: "applications.csv" })} busy={download.isPending} data-testid="applications-export">
              Export as CSV
            </Button>
            <LinkButton href="/jobs" variant="primary">
              Find postings
            </LinkButton>
          </>
        }
      />
      <Tabs
        label="Views"
        value={tab}
        onValueChange={setTab}
        tabs={[
          {
            value: "board",
            label: "Board",
            content: (
              <QueryState query={kanban} what="The board" isEmpty={(d) => d.total === 0} empty={empty}>
                {(d) => <Board data={d} />}
              </QueryState>
            ),
          },
          {
            value: "table",
            label: "Table",
            content: (
              <QueryState query={list} what="Applications">
                {(rows) => (
                  <DataTable
                    testId="applications"
                    rows={rows}
                    rowKey={(r) => r.id}
                    caption="Applications"
                    searchLabel="Search applications"
                    emptyTitle={status ? "No applications at this stage" : "No applications yet"}
                    emptyHint={status ? "Choose another stage." : "Start an application from a posting."}
                    initialSort={{ key: "updated", dir: "desc" }}
                    filters={<FilterSelect label="Stage" value={status} onChange={setStatus} testId="applications-status" options={((kanban.data?.order ?? []) as string[]).map((s) => ({ value: s, label: humanize(s) }))} />}
                    columns={[
                      { key: "title", header: "Role", value: (r) => r.title, cell: (r) => <Link href={`/applications/${r.id}`} className="font-semibold">{r.title}</Link> },
                      { key: "employer", header: "Employer", value: (r) => r.employer, cell: (r) => r.employer },
                      { key: "status", header: "Stage", value: (r) => r.status, cell: (r) => <Status value={r.status} /> },
                      { key: "score", header: "Relevance", value: (r) => r.score, align: "right", cell: (r) => <span className="num">{fmtNumber(r.score, 0, "not scored")}</span>, wide: true },
                      { key: "location", header: "Location", value: (r) => r.location, cell: (r) => r.location ?? "Not stated", wide: true },
                      { key: "via", header: "Sent through", value: (r) => r.connector_key, cell: (r) => humanize(r.connector_key), wide: true },
                      { key: "submitted", header: "Submitted", value: (r) => r.submitted_at, cell: (r) => fmtDateTime(r.submitted_at, "Not yet"), wide: true },
                      { key: "updated", header: "Updated", value: (r) => r.updated_at, cell: (r) => fmtDateTime(r.updated_at) },
                    ]}
                  />
                )}
              </QueryState>
            ),
          },
        ]}
      />
    </>
  );
}
