"use client";

import Link from "next/link";
import { useState } from "react";
import { DropdownMenu as M } from "radix-ui";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { cn, fmtNumber, humanize, relTime, toneFor, TONE_VAR, type Rec } from "@/lib/utils";

/** The stages an application can move to are decided by the server; the menu asks for them when it opens. */
function MoveMenu({ card, onMove, busy }: { card: Rec; onMove: (to: string) => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const detail = useGet<Rec>("/applications/{app_id}", { path: { app_id: card.id } }, { enabled: open });
  const allowed = (detail.data?.allowed_transitions ?? []) as string[];
  return (
    <M.Root open={open} onOpenChange={setOpen}>
      <M.Trigger asChild>
        <Button size="sm" variant="ghost" busy={busy} data-testid="card-move" aria-label={`Move ${card.title} at ${card.employer} to another stage`}>
          Move
        </Button>
      </M.Trigger>
      <M.Portal>
        <M.Content align="start" sideOffset={4} className="z-50 min-w-48 rounded-md border border-rule bg-surface p-1 text-sm">
          <M.Label className="px-2.5 py-1 text-xs font-semibold text-ink-2">Move to</M.Label>
          {detail.isPending ? (
            <div className="px-2.5 py-1.5">
              <Spinner label="Checking what is allowed" />
            </div>
          ) : allowed.length === 0 ? (
            <p className="px-2.5 py-1.5 text-ink-2">No move is possible from this stage.</p>
          ) : (
            allowed.map((s) => (
              <M.Item key={s} onSelect={() => onMove(s)} data-testid={`move-to-${s}`} className="cursor-default rounded-sm px-2.5 py-1.5 outline-none data-[highlighted]:bg-sunken">
                {humanize(s)}
              </M.Item>
            ))
          )}
        </M.Content>
      </M.Portal>
    </M.Root>
  );
}

export function Board({ data }: { data: Rec }) {
  const [over, setOver] = useState<string | null>(null);
  const [hideEmpty, setHideEmpty] = useState(true);
  const move = useAct((a: { id: string; to: string }) => api.post("/applications/{app_id}/transition", { to: a.to, reason: "moved on the board" }, { path: { app_id: a.id } }), {
    success: (_r, a) => `Moved to ${humanize(a.to).toLowerCase()}.`,
  });
  const order = data.order as string[];
  const columns = data.columns as Record<string, Rec[]>;
  const shown = order.filter((s) => !hideEmpty || (columns[s] ?? []).length > 0);
  return (
    <div>
      <label className="mb-3 flex items-center gap-2 text-sm">
        <input type="checkbox" className="h-4 w-4 accent-(--airway)" checked={hideEmpty} onChange={(e) => setHideEmpty(e.target.checked)} data-testid="board-hide-empty" />
        Hide empty stages
      </label>
      <div className="flex gap-3 overflow-x-auto pb-3" data-testid="board" role="list" aria-label="Applications by stage">
        {shown.map((status) => {
          const cards = columns[status] ?? [];
          return (
            <section
              key={status}
              role="listitem"
              aria-label={`${humanize(status)}, ${cards.length}`}
              data-testid={`column-${status}`}
              onDragOver={(e) => {
                e.preventDefault();
                setOver(status);
              }}
              onDragLeave={() => setOver((s) => (s === status ? null : s))}
              onDrop={(e) => {
                e.preventDefault();
                setOver(null);
                const id = e.dataTransfer.getData("text/cp-application");
                const from = e.dataTransfer.getData("text/cp-status");
                if (id && from !== status) move.mutate({ id, to: status });
              }}
              className={cn("flex w-64 shrink-0 flex-col rounded-md border bg-sunken/50", over === status ? "border-airway" : "border-rule")}
            >
              <h3 className="flex items-center justify-between border-b-2 px-3 py-2 text-sm" style={{ borderColor: TONE_VAR[toneFor(status) === "neutral" ? "neutral" : toneFor(status)] }}>
                <span>{humanize(status)}</span>
                <span className="num font-sans text-xs font-normal text-ink-2">{cards.length}</span>
              </h3>
              <ul className="flex min-h-16 flex-col gap-2 p-2">
                {cards.map((c) => (
                  <li
                    key={c.id}
                    draggable
                    onDragStart={(e) => {
                      e.dataTransfer.setData("text/cp-application", c.id);
                      e.dataTransfer.setData("text/cp-status", status);
                      e.dataTransfer.effectAllowed = "move";
                    }}
                    className="cursor-grab rounded-sm border border-rule bg-surface p-2.5 text-sm active:cursor-grabbing"
                    data-testid="board-card"
                  >
                    <Link href={`/applications/${c.id}`} className="font-semibold">
                      {c.title}
                    </Link>
                    <p className="text-ink-2">{c.employer}</p>
                    <p className="mt-1 text-xs text-ink-2">
                      {c.score !== null && c.score !== undefined ? `Relevance ${fmtNumber(c.score, 0)}. ` : ""}Updated {relTime(c.updated_at)}
                      {c.priority && c.priority !== "normal" ? `. ${humanize(c.priority)} priority` : ""}
                    </p>
                    <div className="mt-1">
                      <MoveMenu card={c} busy={move.isPending && move.variables?.id === c.id} onMove={(to) => move.mutate({ id: c.id, to })} />
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          );
        })}
      </div>
      <p className="text-xs text-ink-2">Drag a card to another stage, or use Move on the card. The server refuses moves that skip a required step, such as submitting without an approval.</p>
    </div>
  );
}
