import { Badge, Status } from "@/components/ui/feedback";
import { Meter, ScoreBar } from "@/components/ui/layout";
import { fmtNumber, humanize, type Rec } from "@/lib/utils";

/** The label is fixed by the product: this is fit with verified facts, never a chance of being hired. */
export const SCORE_LABEL = "Internal relevance, not a hiring probability";

export function ScoreCell({ match }: { match: Rec | null | undefined }) {
  if (!match) return <span className="text-sm text-ink-2">Not scored</span>;
  return (
    <div className="flex min-w-40 flex-col gap-1" title={SCORE_LABEL}>
      <div className="flex items-baseline gap-2">
        <span className="num font-display text-xl font-semibold" data-testid="score-value">
          {fmtNumber(match.score, 0)}
        </span>
        <span className="text-xs text-ink-2">of 100, {humanize(match.band).toLowerCase()} band</span>
      </div>
      <ScoreBar score={match.score} label={`${SCORE_LABEL}: ${fmtNumber(match.score, 0)} of 100`} />
      <div className="flex flex-wrap gap-1">
        <Status value={match.eligibility} label={match.eligibility === "eligible" ? "Passes hard requirements" : match.eligibility === "ineligible" ? "Fails a hard requirement" : "A hard requirement is unknown"} />
        {match.unknown_weight > 0 ? <Badge tone="caution">{fmtNumber(match.unknown_weight, 0)} points unknown</Badge> : null}
      </div>
    </div>
  );
}

function list(values: unknown): string {
  return Array.isArray(values) && values.length ? values.map((v) => humanize(String(v))).join(", ") : "none";
}

function Detail({ detail }: { detail: Rec }) {
  const rows: Array<[string, string]> = [];
  for (const [k, v] of Object.entries(detail ?? {})) {
    if (v === null || v === undefined || v === "") continue;
    rows.push([humanize(k), Array.isArray(v) ? list(v) : typeof v === "object" ? JSON.stringify(v) : String(v)]);
  }
  if (!rows.length) return null;
  return (
    <dl className="mt-2 grid gap-x-6 gap-y-1 text-xs sm:grid-cols-2">
      {rows.map(([k, v]) => (
        <div key={k} className="min-w-0">
          <dt className="font-semibold text-ink-2">{k}</dt>
          <dd className="break-words">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Every component of the score with what was earned, the evidence used, the gaps and what is unknown. */
export function ScoreBreakdown({ score }: { score: Rec }) {
  const components = (score.components ?? []) as Rec[];
  const gates = (score.gates ?? []) as Rec[];
  return (
    <div data-testid="score-breakdown">
      <div className="flex flex-wrap items-end gap-x-8 gap-y-3">
        <div>
          <p className="text-xs font-semibold text-ink-2" data-testid="score-label">
            {SCORE_LABEL}
          </p>
          <p className="num font-display text-3xl font-semibold">
            {fmtNumber(score.score, 0)} <span className="text-base font-normal text-ink-2">of 100, {humanize(score.band).toLowerCase()} band</span>
          </p>
        </div>
        <ScoreBar score={score.score} label={`${SCORE_LABEL}: ${fmtNumber(score.score, 0)} of 100`} className="w-64 pb-2" />
        <p className="max-w-md pb-1 text-xs text-ink-2">
          {fmtNumber(score.earned_points, 1)} points earned from {fmtNumber(score.known_weight, 0)} that could be assessed. {fmtNumber(score.unknown_weight, 0)} points could not be assessed and count as neither for nor against you. Ticks mark the bands at 60, 70, 80 and 90.
        </p>
      </div>
      <p className="mt-1 text-xs text-ink-2">{score.label}</p>

      <h3 className="mt-6 mb-2">Hard requirements</h3>
      {gates.length === 0 ? (
        <p className="text-sm text-ink-2">The posting states no hard requirement that could be checked.</p>
      ) : (
        <ul className="flex flex-col gap-2" data-testid="hard-gates">
          {gates.map((g) => (
            <li key={g.key} className="strip" style={{ ["--strip" as string]: g.status === "pass" ? "var(--terrain)" : g.status === "fail" ? "var(--alert)" : "var(--caution)" }}>
              <span className="strip-tab" aria-hidden />
              <div className="px-4 py-2 text-sm">
                <p>
                  <span className="font-semibold">{humanize(g.key)}:</span> {g.requirement} <Status value={g.status} label={g.status === "pass" ? "Met" : g.status === "fail" ? "Not met" : "Unknown"} />
                </p>
                <p className="text-ink-2">{g.reason}</p>
                {((g.evidence ?? []) as Rec[]).map((e, i) => (
                  <p key={i} className="text-xs text-ink-2">
                    Evidence: {e.text}
                  </p>
                ))}
              </div>
            </li>
          ))}
        </ul>
      )}

      <h3 className="mt-6 mb-2">Components</h3>
      <ul className="flex flex-col gap-2" data-testid="score-components">
        {components.map((c) => (
          <li key={c.key} className="rounded-md border border-rule bg-surface p-3">
            <div className="grid items-center gap-x-4 gap-y-1 sm:grid-cols-[12rem_minmax(0,1fr)_8rem]">
              <p className="font-semibold">{humanize(c.key)}</p>
              <Meter value={c.earned} max={c.weight} label={`${humanize(c.key)}: ${fmtNumber(c.earned, 1)} of ${fmtNumber(c.weight, 0)} points`} tone={c.state === "unknown" ? "caution" : "airway"} />
              <p className="num text-sm sm:text-right">
                {fmtNumber(c.earned, 1)} of {fmtNumber(c.weight, 0)}
                {c.state !== "scored" ? <span className="ml-1 text-caution">({humanize(c.state).toLowerCase()})</span> : null}
              </p>
            </div>
            <Detail detail={c.detail} />
            <div className="mt-2 grid gap-3 text-sm md:grid-cols-3">
              <div>
                <p className="text-xs font-semibold text-ink-2">Evidence from your verified facts</p>
                {((c.evidence ?? []) as Rec[]).length === 0 ? (
                  <p className="text-ink-2">None used.</p>
                ) : (
                  <ul className="list-disc pl-4">
                    {((c.evidence ?? []) as Rec[]).slice(0, 6).map((e, i) => (
                      <li key={i} className="break-words">
                        {e.text ?? e.term ?? humanize(String(e.key ?? ""))}
                      </li>
                    ))}
                    {(c.evidence as Rec[]).length > 6 ? <li className="text-ink-2">and {(c.evidence as Rec[]).length - 6} more</li> : null}
                  </ul>
                )}
              </div>
              <div>
                <p className="text-xs font-semibold text-ink-2">Gaps</p>
                {((c.gaps ?? []) as unknown[]).length === 0 ? <p className="text-ink-2">None found.</p> : <ul className="list-disc pl-4">{(c.gaps as unknown[]).map((g, i) => <li key={i}>{typeof g === "string" ? humanize(g) : ((g as Rec).text ?? (g as Rec).gap ?? JSON.stringify(g))}</li>)}</ul>}
              </div>
              <div>
                <p className="text-xs font-semibold text-ink-2">Unknown</p>
                {((c.unknowns ?? []) as unknown[]).length === 0 ? (
                  <p className="text-ink-2">Nothing unknown.</p>
                ) : (
                  <ul className="list-disc pl-4 text-caution">
                    {(c.unknowns as unknown[]).map((u, i) => (
                      <li key={i}>{typeof u === "string" ? u : ((u as Rec).text ?? (u as Rec).reason ?? JSON.stringify(u))}</li>
                    ))}
                  </ul>
                )}
                {c.unknown_weight > 0 ? <p className="mt-1 text-xs text-ink-2">{fmtNumber(c.unknown_weight, 1)} points left out of the total.</p> : null}
              </div>
            </div>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-ink-2">Scoring engine {score.engine_version}. Scores change when your verified facts, your preferences or the posting change.</p>
    </div>
  );
}
