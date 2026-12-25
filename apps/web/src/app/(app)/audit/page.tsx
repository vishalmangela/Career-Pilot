"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { problemText, useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, Notice, QueryState } from "@/components/ui/feedback";
import { Field, FilterSelect, Input } from "@/components/ui/form";
import { KeyValue, PageHeader, Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDateTime, humanize, shortHash, type Rec } from "@/lib/utils";

const PAGE = 100;
const TARGETS = ["application", "approval", "document", "email_message", "fact", "interview", "job", "policy", "project", "provider", "resume", "secret", "session", "user"];

function detailText(detail: unknown): string {
  if (!detail || typeof detail !== "object") return "";
  return Object.entries(detail as Rec)
    .filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && v.length === 0))
    .map(([k, v]) => `${humanize(k).toLowerCase()}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join("; ");
}

function EventDialog({ ev, onClose }: { ev: Rec; onClose: () => void }) {
  return (
    <Dialog open wide onOpenChange={(o) => !o && onClose()} title={`Event ${ev.seq}: ${ev.action}`} description="One entry of the audit log. Entries are chained: each holds the hash of the one before it.">
      <KeyValue
        columns={2}
        items={[
          ["When", fmtDateTime(ev.created_at)],
          ["Who", `${humanize(ev.actor_type)}${ev.actor_id ? ` ${ev.actor_id}` : ""}`],
          ["What", ev.action],
          ["On", ev.target_type ? `${humanize(ev.target_type)} ${ev.target_id ?? ""}` : "Nothing specific"],
          ["From address", ev.ip ?? "not recorded"],
          ["Reference", ev.correlation_id ?? "none"],
          ["Hash", <code key="h" className="text-xs break-all">{ev.hash}</code>],
          ["Hash of the entry before", <code key="p" className="text-xs break-all">{ev.prev_hash ?? "first entry"}</code>],
        ]}
      />
      <h3 className="mt-4 mb-1 text-base">Detail</h3>
      <pre className="max-h-72 overflow-auto rounded-md border border-rule bg-sunken p-3 text-xs break-words whitespace-pre-wrap" data-testid="audit-detail">
        {JSON.stringify(ev.detail ?? {}, null, 2)}
      </pre>
      <p className="mt-2 text-xs text-ink-2">Secrets, message bodies and transcripts are never written to the log; sensitive fields are replaced before an entry is stored.</p>
    </Dialog>
  );
}

export default function AuditPage() {
  const [action, setAction] = useState("");
  const [applied, setApplied] = useState("");
  const [target, setTarget] = useState("");
  const [older, setOlder] = useState<Rec[]>([]);
  const [open, setOpen] = useState<Rec | null>(null);
  const [end, setEnd] = useState(false);
  const q = useGet<Rec[]>("/audit", { query: { action: applied || undefined, target_type: target || undefined, limit: PAGE } });
  const integrity = useGet<Rec>("/audit/integrity", undefined, { staleTime: 30_000 });
  // a new filter starts a new list
  useEffect(() => {
    setOlder([]);
    setEnd(false);
  }, [applied, target]);
  const first = q.data ?? [];
  const rows = [...first, ...older.filter((o) => !first.some((f) => f.seq === o.seq))];
  const more = useAct(
    () => api.get<Rec[]>("/audit", { query: { action: applied || undefined, target_type: target || undefined, limit: PAGE, before_seq: Math.min(...rows.map((r) => Number(r.seq))) } }),
    {
      invalidate: false,
      onDone: (res) => {
        setOlder((cur) => [...cur, ...res]);
        if (res.length < PAGE) setEnd(true);
      },
    },
  );
  const verify = useAct(() => integrity.refetch(), { invalidate: false, success: "The chain was checked again." });
  return (
    <>
      <PageHeader title="Audit" lead="Every decision and every external effect, in order. The log cannot be edited from the product, and its chain of hashes shows whether an entry was changed or removed." />

      <Section title="Integrity of the log">
        <QueryState query={integrity} what="The integrity check" lines={2}>
          {(d) => (
            <Notice
              tone={d.ok ? "terrain" : "alert"}
              title={d.ok ? `The chain is intact across ${d.events} entr${d.events === 1 ? "y" : "ies"}` : `The chain is broken at entry ${d.broken_at}`}
              action={
                <Button size="sm" onClick={() => verify.mutate()} busy={verify.isPending || integrity.isFetching} data-testid="audit-verify">
                  Check again
                </Button>
              }
            >
              <span data-testid="audit-integrity">
                {d.ok ? "Each entry's hash matches its content and the entry before it." : "An entry at or after this point was changed or removed outside the product. Treat later entries as unverified and investigate."}
              </span>
            </Notice>
          )}
        </QueryState>
      </Section>

      <Section title="Entries" lead="Newest first. Filter by the exact action name (for example auth.login or approval.approved) or by what the entry is about.">
        <form
          className="mb-3 flex flex-wrap items-end gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            setApplied(action.trim());
          }}
        >
          <Field label="Action" optional className="w-64">{(p) => <Input {...p} value={action} onChange={(e) => setAction(e.target.value)} placeholder="auth.login" maxLength={80} data-testid="audit-action" />}</Field>
          <FilterSelect label="About" value={target} onChange={setTarget} testId="audit-target" options={TARGETS.map((t) => ({ value: t, label: humanize(t) }))} />
          <Button type="submit" data-testid="audit-apply">
            Apply
          </Button>
          {applied || target ? (
            <Button
              variant="ghost"
              onClick={() => {
                setAction("");
                setApplied("");
                setTarget("");
              }}
              data-testid="audit-clear"
            >
              Clear filters
            </Button>
          ) : null}
        </form>
        <QueryState query={q} what="The audit log">
          {() => (
            <>
              <DataTable
                testId="audit"
                rows={rows}
                rowKey={(r) => String(r.seq)}
                caption="Audit entries"
                searchLabel="Search the entries shown"
                emptyTitle="No entry matches"
                emptyHint="Clear the filters to see every entry."
                initialSort={{ key: "seq", dir: "desc" }}
                pageSize={50}
                columns={[
                  { key: "seq", header: "No.", value: (r) => Number(r.seq), align: "right", cell: (r) => <span className="num">{r.seq}</span> },
                  { key: "when", header: "When", value: (r) => r.created_at, cell: (r) => <span className="whitespace-nowrap">{fmtDateTime(r.created_at)}</span> },
                  { key: "action", header: "Action", value: (r) => r.action, cell: (r) => <code className="text-sm font-semibold">{r.action}</code> },
                  { key: "actor", header: "By", value: (r) => r.actor_type, cell: (r) => <Badge tone={r.actor_type === "user" ? "airway" : "neutral"}>{humanize(r.actor_type)}</Badge>, wide: true },
                  { key: "target", header: "About", value: (r) => `${r.target_type ?? ""} ${r.target_id ?? ""}`, cell: (r) => (r.target_type ? <span>{humanize(r.target_type)} <code className="text-xs text-ink-2">{String(r.target_id ?? "").slice(0, 8)}</code></span> : ""), wide: true },
                  { key: "detail", header: "Detail", value: (r) => detailText(r.detail), cell: (r) => <span className="line-clamp-2 text-sm break-words text-ink-2">{detailText(r.detail)}</span>, wide: true },
                  { key: "hash", header: "Hash", value: (r) => r.hash, cell: (r) => <code className="text-xs">{shortHash(r.hash, 10)}</code>, wide: true },
                  {
                    key: "open",
                    header: "Entry",
                    cell: (r) => (
                      <Button size="sm" onClick={() => setOpen(r)} data-testid="audit-open">
                        Open
                      </Button>
                    ),
                  },
                ]}
              />
              <div className="mt-3 flex flex-wrap items-center gap-3">
                {rows.length && !end && first.length >= PAGE ? (
                  <Button onClick={() => more.mutate()} busy={more.isPending} data-testid="audit-older">
                    Load older entries
                  </Button>
                ) : rows.length ? (
                  <p className="text-sm text-ink-2">All matching entries are shown ({rows.length}).</p>
                ) : null}
                {more.isError ? <p className="text-sm text-alert">{problemText(more.error)}</p> : null}
              </div>
            </>
          )}
        </QueryState>
      </Section>
      {open ? <EventDialog ev={open} onClose={() => setOpen(null)} /> : null}
    </>
  );
}
