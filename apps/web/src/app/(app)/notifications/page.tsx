"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Badge, EmptyState, QueryState } from "@/components/ui/feedback";
import { Checkbox } from "@/components/ui/form";
import { PageHeader, Strip, Toolbar } from "@/components/ui/layout";
import { humanize, relTime, toneFor, type Rec } from "@/lib/utils";

/** The API links to application workspaces as /interview/<id>; both spellings are routed. */
export default function NotificationsPage() {
  const [unreadOnly, setUnreadOnly] = useState(false);
  const q = useGet<Rec>("/notifications", { query: { unread: unreadOnly || undefined, limit: 200 } });
  const read = useAct((ids: string[] | null) => api.post("/notifications/read", { ids }), { success: (_r, ids) => (ids ? null : "All notifications marked as read.") });
  return (
    <>
      <PageHeader
        title="Notifications"
        lead="Things that happened while you were away. Notifications never contain the content of a message, only where to find it."
        actions={
          <Button onClick={() => read.mutate(null)} busy={read.isPending && read.variables === null} disabled={!q.data || q.data.unread === 0} data-testid="mark-all-read">
            Mark all as read
          </Button>
        }
      />
      <Toolbar>
        <Checkbox label="Unread only" checked={unreadOnly} onChange={(e) => setUnreadOnly(e.target.checked)} data-testid="unread-only" />
      </Toolbar>
      <QueryState query={q} what="Notifications" isEmpty={(d) => (d.items as Rec[]).length === 0} empty={<EmptyState title={unreadOnly ? "No unread notifications" : "No notifications yet"}>Approvals to decide, replies from employers and finished runs are listed here.</EmptyState>}>
        {(d) => (
          <ul className="flex flex-col gap-2" data-testid="notifications-list">
            {(d.items as Rec[]).map((n) => (
              <Strip as="li" key={n.id} tone={n.read_at ? "neutral" : toneFor(n.severity) === "neutral" ? "airway" : toneFor(n.severity)}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className={n.read_at ? "text-ink" : "font-semibold text-ink"}>{n.title}</p>
                    {n.body ? <p className="text-sm text-ink-2">{n.body}</p> : null}
                    <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-2">
                      <Badge>{humanize(n.kind)}</Badge>
                      <span>{relTime(n.created_at)}</span>
                      {n.read_at ? <span>Read</span> : <span className="font-semibold text-ink">Unread</span>}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    {n.link && String(n.link).startsWith("/") ? (
                      <Link href={n.link} className="text-sm font-semibold">
                        Open
                      </Link>
                    ) : null}
                    {!n.read_at ? (
                      <Button size="sm" variant="ghost" onClick={() => read.mutate([n.id])}>
                        Mark as read
                      </Button>
                    ) : null}
                  </div>
                </div>
              </Strip>
            ))}
          </ul>
        )}
      </QueryState>
    </>
  );
}
