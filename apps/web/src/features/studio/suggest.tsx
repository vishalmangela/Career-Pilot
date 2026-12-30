import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { humanize, type Rec } from "@/lib/utils";

type Line = { text: string; fact_ids?: string[]; structural?: boolean };

const WHY: Record<string, string> = {
  no_permitted_provider: "No AI service may receive your career details yet. Connect one under Providers and tick the box that allows it.",
  model_not_enabled_for_capability: "AI is switched off for this task. Switch it on under Agents, or connect an AI service under Providers.",
};

/** Better wording from the approved AI service. It only fills the editor: the person compares, then saves. */
export function SuggestWording({ kind, lines, apply }: { kind: "resume" | "letter"; lines: Line[]; apply: (index: number, text: string) => void }) {
  const [found, setFound] = useState<{ index: number; before: string; after: string }[] | null>(null);
  const [reason, setReason] = useState<string | null>(null);
  const ask = useAct(
    async () => {
      const sent = lines.map((l) => ({ text: l.text, fact_ids: l.fact_ids ?? [] }));
      return { sent, res: await api.post<Rec>("/studio/wording", { kind, lines: sent }) };
    },
    {
      invalidate: false,
      onDone: ({ sent, res }) => {
        setReason(res.reason as string | null);
        setFound((res.suggestions as (string | null)[]).flatMap((after, index) => (after ? [{ index, before: sent[index]!.text, after }] : [])));
      },
    },
  );
  const use = (picked: { index: number; after: string }[]) => {
    picked.forEach((s) => apply(s.index, s.after));
    setFound((f) => (f ?? []).filter((s) => !picked.some((p) => p.index === s.index)));
  };
  return (
    <div className="flex flex-col gap-3">
      <div>
        <Button onClick={() => ask.mutate()} busy={ask.isPending} data-testid="suggest-wording">
          Improve wording with AI
        </Button>
      </div>
      {reason ? <Notice title="No suggestions">{WHY[reason] ?? `Reason: ${humanize(reason)}.`}</Notice> : null}
      {found && !reason && !found.length ? <p className="text-sm text-ink-2">No more suggestions. Nothing is saved until you press Save.</p> : null}
      {found?.length ? (
        <section className="rounded-md border border-rule p-3 text-sm" aria-label="Suggested wording" data-testid="suggestions">
          <p className="mb-2">Compare each suggestion with your own line. Use only what is true. Nothing is saved until you press Save.</p>
          <ul className="flex flex-col gap-3">
            {found.map((s) => (
              <li key={s.index} className="border-t border-rule pt-2">
                <p className="text-ink-2">Now: {s.before}</p>
                <p className="my-1 font-medium">Suggested: {s.after}</p>
                <Button onClick={() => use([s])}>Use this</Button>
              </li>
            ))}
          </ul>
          {found.length > 1 ? (
            <Button className="mt-3" onClick={() => use(found)}>
              Use all
            </Button>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}
