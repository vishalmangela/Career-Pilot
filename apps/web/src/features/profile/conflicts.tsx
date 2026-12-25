"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Badge, EmptyState, QueryState, Status } from "@/components/ui/feedback";
import { Field, FilterSelect, Input } from "@/components/ui/form";
import { Strip, Toolbar } from "@/components/ui/layout";
import { humanize, type Rec } from "@/lib/utils";

function ConflictCard({ conflict, facts }: { conflict: Rec; facts: Map<string, Rec> }) {
  const [reject, setReject] = useState<Set<string>>(new Set());
  const [resolution, setResolution] = useState("");
  const act = useAct((action: "resolve" | "dismiss") => api.post("/profile/conflicts/{conflict_id}", { action, resolution, reject_fact_ids: action === "resolve" ? [...reject] : [] }, { path: { conflict_id: conflict.id } }), {
    success: (_r, a) => (a === "resolve" ? "Conflict resolved." : "Conflict dismissed."),
  });
  const open = conflict.status === "open";
  return (
    <Strip as="li" tone={open ? "caution" : "neutral"} data-testid="conflict">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="font-semibold">{conflict.description}</p>
        <span className="flex gap-2">
          <Badge>{humanize(conflict.kind)}</Badge>
          <Status value={conflict.status} />
        </span>
      </div>
      <ul className="mt-2 flex flex-col gap-1.5">
        {(conflict.fact_ids as string[]).map((id) => {
          const f = facts.get(id);
          return (
            <li key={id} className="flex items-start gap-2 text-sm">
              {open ? (
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4 accent-(--alert)"
                  aria-label={`Reject: ${f?.title ?? id}`}
                  checked={reject.has(id)}
                  onChange={(e) =>
                    setReject((s) => {
                      const n = new Set(s);
                      if (e.target.checked) n.add(id);
                      else n.delete(id);
                      return n;
                    })
                  }
                />
              ) : null}
              <span className="min-w-0">
                {f ? (
                  <>
                    <span className="font-semibold">{f.title}</span>
                    <span className="text-ink-2">
                      {" "}
                      from {f.source_filename ?? humanize(f.origin)}
                      {f.source_page ? `, page ${f.source_page}` : ""}
                    </span>
                    {f.source_excerpt ? <span className="block text-xs text-ink-2 italic">{f.source_excerpt}</span> : null}
                  </>
                ) : (
                  <span className="text-ink-2">A fact that is no longer listed</span>
                )}
              </span>
            </li>
          );
        })}
      </ul>
      {open ? (
        <div className="mt-3 flex flex-wrap items-end gap-3 border-t border-rule pt-3">
          <Field label="What is correct" optional className="min-w-56 flex-1">
            {(p) => <Input {...p} value={resolution} onChange={(e) => setResolution(e.target.value)} maxLength={1000} />}
          </Field>
          <Button variant="primary" busy={act.isPending && act.variables === "resolve"} onClick={() => act.mutate("resolve")} data-testid="conflict-resolve">
            {reject.size ? `Resolve and reject ${reject.size} ticked` : "Mark as resolved"}
          </Button>
          <Button variant="ghost" busy={act.isPending && act.variables === "dismiss"} onClick={() => act.mutate("dismiss")}>
            Not a conflict
          </Button>
        </div>
      ) : conflict.resolution ? (
        <p className="mt-2 text-sm text-ink-2">Resolution: {conflict.resolution}</p>
      ) : null}
    </Strip>
  );
}

export function ConflictsTab() {
  const [status, setStatus] = useState("open");
  const q = useGet<Rec[]>("/profile/conflicts", { query: { status: status || undefined } });
  const facts = useGet<Rec[]>("/profile/facts");
  const refresh = useAct(() => api.post<Rec>("/profile/conflicts/refresh"), { success: (r) => `Checked again: ${Object.entries(r).map(([k, v]) => `${v} ${humanize(k).toLowerCase()}`).join(", ") || "nothing new"}.` });
  const byId = new Map((facts.data ?? []).map((f) => [f.id as string, f]));
  return (
    <>
      <Toolbar>
        <FilterSelect label="Show" value={status} onChange={setStatus} all="All" options={[{ value: "open", label: "Open" }, { value: "resolved", label: "Resolved" }, { value: "dismissed", label: "Dismissed" }]} testId="conflicts-status" />
        <Button onClick={() => refresh.mutate()} busy={refresh.isPending} data-testid="conflicts-refresh">
          Check for contradictions again
        </Button>
      </Toolbar>
      <p className="prose-measure mb-4 text-sm text-ink-2">Facts that contradict each other are kept out of every document and answer until you say which one is right. Tick the fact that is wrong, then resolve.</p>
      <QueryState query={q} what="Conflicts" empty={<EmptyState title={status === "open" ? "No open contradictions" : "Nothing to show"}>Dates, employers and credentials from your documents agree with each other.</EmptyState>}>
        {(rows) => (
          <ul className="flex flex-col gap-3">
            {rows.map((c) => (
              <ConflictCard key={c.id} conflict={c} facts={byId} />
            ))}
          </ul>
        )}
      </QueryState>
    </>
  );
}
