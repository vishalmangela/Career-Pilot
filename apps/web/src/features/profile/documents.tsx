"use client";

import { useRef, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useDownload, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { Panel } from "@/components/ui/layout";
import { DataTable, type Column } from "@/components/ui/table";
import { fmtBytes, fmtDateTime, humanize, type Rec } from "@/lib/utils";
import { CONFIDENTIALITY } from "./facts";

const DOC_KINDS = ["resume", "letter", "certificate", "education", "project", "achievement", "review", "portfolio", "profile_export", "job_description", "other"];

export function DocumentsTab() {
  const q = useGet<Rec[]>("/profile/documents");
  const fileRef = useRef<HTMLInputElement>(null);
  const [kind, setKind] = useState("resume");
  const [conf, setConf] = useState("restricted");
  const [extract, setExtract] = useState(true);
  const [accept, setAccept] = useState(true);
  const [picked, setPicked] = useState<string | null>(null);
  const [result, setResult] = useState<Rec | null>(null);
  const download = useDownload();
  const upload = useAct(
    () => {
      const file = fileRef.current?.files?.[0];
      if (!file) return Promise.reject(new Error("Choose a file first."));
      const form = new FormData();
      form.append("file", file);
      form.append("kind", kind);
      form.append("confidentiality", conf);
      form.append("extract", String(extract));
      form.append("accept", String(accept && extract && kind === "resume"));
      return api.upload<Rec>("/profile/documents", form);
    },
    {
      success: "Document stored.",
      onDone: (r) => {
        setResult(r);
        setPicked(null);
        if (fileRef.current) fileRef.current.value = "";
      },
    },
  );
  const reextract = useAct((id: string) => api.post<Rec>("/profile/documents/{doc_id}/extract", undefined, { path: { doc_id: id } }), { success: "Facts extracted again. New ones need your verification.", onDone: setResult });
  const remove = useAct((id: string) => api.del("/profile/documents/{doc_id}", { path: { doc_id: id } }), { success: "Document deleted." });

  const columns: Column<Rec>[] = [
    { key: "name", header: "File", value: (d) => d.filename, cell: (d) => <span className="font-semibold break-all">{d.filename}</span> },
    { key: "kind", header: "Kind", value: (d) => humanize(d.kind), cell: (d) => humanize(d.kind) },
    { key: "size", header: "Size", value: (d) => d.size, cell: (d) => `${fmtBytes(d.size)}${d.page_count ? `, ${d.page_count} page${d.page_count === 1 ? "" : "s"}` : ""}`, wide: true },
    {
      key: "scan",
      header: "Safety scan",
      value: (d) => d.scan_status,
      cell: (d) => (
        <div>
          <Status value={d.scan_status} />
          {((d.scan_detail?.findings ?? []) as string[]).length ? <p className="mt-1 text-xs text-alert">{(d.scan_detail.findings as string[]).join("; ")}</p> : null}
          {((d.meta?.warnings ?? []) as string[]).length ? <p className="mt-1 text-xs text-caution">{(d.meta.warnings as string[]).join("; ")}</p> : null}
        </div>
      ),
    },
    { key: "state", header: "Reading", value: (d) => d.status, cell: (d) => <Status value={d.status} />, wide: true },
    { key: "conf", header: "Confidentiality", value: (d) => d.confidentiality, cell: (d) => humanize(d.confidentiality), wide: true },
    { key: "when", header: "Uploaded", value: (d) => d.created_at, cell: (d) => fmtDateTime(d.created_at), wide: true },
    {
      key: "actions",
      header: "Actions",
      cell: (d) => (
        <div className="flex flex-wrap gap-1">
          <Button size="sm" onClick={() => download.mutate({ path: "/profile/documents/{doc_id}/download", opts: { path: { doc_id: d.id } }, name: d.filename })} data-testid="doc-download">
            Download
          </Button>
          <Button size="sm" variant="ghost" busy={reextract.isPending && reextract.variables === d.id} onClick={() => reextract.mutate(d.id)}>
            Read again
          </Button>
          <ConfirmButton label="Delete" confirmLabel="Delete document" explain="The file is removed. Facts already verified from it stay." onConfirm={() => remove.mutate(d.id)} busy={remove.isPending} />
        </div>
      ),
    },
  ];

  return (
    <>
      <Panel className="mb-5">
        <h3>Add a document</h3>
        <p className="mt-1 text-sm text-ink-2">PDF, Word or text. The file is scanned, then read for facts. With your own resume, one upload fills your profile and empty preferences. Other documents wait for your verification.</p>
        <form
          className="mt-4 grid items-end gap-4 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)_auto]"
          onSubmit={(e) => {
            e.preventDefault();
            upload.mutate();
          }}
        >
          <Field label="File">{(p) => <Input {...p} ref={fileRef} type="file" accept=".pdf,.docx,.doc,.txt,.md,.rtf" className="h-auto py-1.5" onChange={(e) => setPicked(e.target.files?.[0]?.name ?? null)} data-testid="doc-file" />}</Field>
          <Field label="What it is">
            {(p) => (
              <Select {...p} value={kind} onChange={(e) => setKind(e.target.value)}>
                {DOC_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {humanize(k)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Confidentiality">
            {(p) => (
              <Select {...p} value={conf} onChange={(e) => setConf(e.target.value)}>
                {CONFIDENTIALITY.map((c) => (
                  <option key={c.value} value={c.value}>
                    {c.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Button type="submit" variant="primary" busy={upload.isPending} disabled={!picked} data-testid="doc-upload">
            Upload
          </Button>
          <Checkbox label="Read facts from it now" checked={extract} onChange={(e) => setExtract(e.target.checked)} className="md:col-span-4" />
          {kind === "resume" && extract ? (
            <Checkbox
              label="This is my resume and it is correct. Fill my profile from it and allow it in my documents."
              checked={accept}
              onChange={(e) => setAccept(e.target.checked)}
              className="md:col-span-4"
              data-testid="doc-accept"
            />
          ) : null}
        </form>
        {result ? (
          <Notice tone="terrain" className="mt-4" title="Stored">
            {(() => {
              const x = (result.extraction ?? result) as Rec;
              const a = result.accepted as Rec | undefined;
              if (a) {
                return `Your profile is filled: ${a.verified} fact${a.verified === 1 ? "" : "s"} added and ready to use.${(a.preferences_filled as string[]).length ? ` Preferences filled: ${(a.preferences_filled as string[]).map(humanize).join(", ")}.` : ""}${a.waiting ? ` ${a.waiting} contradict each other or have expired and need your decision on the Facts tab.` : ""} You can correct anything on the Facts tab.`;
              }
              const n = x.facts_created ?? (Array.isArray(x.created) ? x.created.length : undefined);
              return n !== undefined ? `${n} new fact${n === 1 ? "" : "s"} found. They wait for your verification on the Facts tab.${x.open_conflicts ? ` ${x.open_conflicts} open contradiction${x.open_conflicts === 1 ? "" : "s"} to resolve.` : ""}` : "Open the Facts tab to review what was found.";
            })()}
          </Notice>
        ) : null}
      </Panel>
      <QueryState query={q} what="Your documents">
        {(rows) => <DataTable testId="documents" rows={rows} columns={columns} rowKey={(d) => d.id} caption="Uploaded documents" searchLabel="Search documents" emptyTitle="No documents yet" emptyHint="Start with your current resume. Certificates and letters add evidence for individual facts." />}
      </QueryState>
    </>
  );
}
