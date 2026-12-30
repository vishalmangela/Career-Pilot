"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog, Tabs } from "@/components/ui/dialog";
import { Badge, EmptyState, Evidence, Notice, QueryState } from "@/components/ui/feedback";
import { Field, FilterSelect, Input } from "@/components/ui/form";
import { PageHeader, Section, Strip } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { Mailboxes } from "@/features/inbox/mailboxes";
import { useTabParam } from "@/lib/use-tab";
import { fmtDateTime, humanize, relTime, type Rec } from "@/lib/utils";

const TABS = ["sources", "mail", "meetings", "signin"] as const;

const METHOD_TEXT: Record<string, string> = {
  public_feed: "public feed", authorized_api: "authorised API", email_alert: "your alert e-mails", link_import: "links you paste", paste: "pasted text", file_import: "CSV or Excel files",
};
const SUBMIT_TEXT: Record<string, string> = {
  manual: "You apply on the provider's site with the prepared package", sandbox_connector: "Bundled test connector (nothing reaches an employer)", authorized_api: "Authorised API",
};
const INPUT_TEXT: Record<string, string> = { manual: "typing or pasting the question", captions_paste: "captions you paste", microphone: "your own microphone, with consent", consented_audio: "audio every participant consented to" };

function AddSource({ source, onClose }: { source: Rec; onClose: () => void }) {
  const fields = (source.config_fields ?? []) as string[];
  const [label, setLabel] = useState("");
  const [config, setConfig] = useState<Record<string, string>>({});
  const save = useAct(
    () => api.post("/job-sources", { source_key: source.key, label: label.trim(), config: Object.fromEntries(Object.entries(config).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v)) }),
    { success: "Source added. Run a sync to list its postings.", onDone: onClose },
  );
  const missing = fields.length > 0 && !config[fields[0]]?.trim();
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={`Add a ${source.label} source`}
      description={source.notes}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} disabled={!label.trim() || missing} onClick={() => save.mutate()} data-testid="source-save">
            Add source
          </Button>
        </>
      }
    >
      <div className="grid gap-4">
        <Field label="Name for this source" hint="For example the employer whose postings it lists.">{(p) => <Input {...p} value={label} onChange={(e) => setLabel(e.target.value)} maxLength={120} data-testid="source-label" />}</Field>
        {fields.map((f, i) => (
          <Field key={f} label={humanize(f)} optional={i > 0} hint={i === 0 ? `Access: ${source.discovery_auth}.` : undefined}>
            {(p) => <Input {...p} value={config[f] ?? ""} onChange={(e) => setConfig({ ...config, [f]: e.target.value })} maxLength={120} data-testid={`source-${f}`} />}
          </Field>
        ))}
        {source.documentation ? (
          <p className="text-sm text-ink-2">
            Provider documentation:{" "}
            <a href={source.documentation} target="_blank" rel="noreferrer noopener">
              {source.documentation}
            </a>
          </p>
        ) : null}
      </div>
    </Dialog>
  );
}

function SourceRow({ s }: { s: Rec }) {
  const path = { path: { source_id: s.id as string } };
  const sync = useAct(() => api.post<Rec>("/job-sources/{source_id}/sync", undefined, path), { success: (r) => `Sync finished: ${r.listed ?? 0} listed, ${r.created ?? 0} new, ${r.revised ?? 0} changed, ${r.expired ?? 0} expired.` });
  const toggle = useAct(() => api.patch("/job-sources/{source_id}", { enabled: !s.enabled }, path), { success: s.enabled ? "Source paused." : "Source resumed." });
  const remove = useAct(() => api.del("/job-sources/{source_id}", path), { success: "Source removed. Postings already imported are kept." });
  const last = (s.last_result ?? {}) as Rec;
  return (
    <Strip as="li" tone={s.last_error ? "alert" : s.enabled ? "terrain" : "neutral"} data-testid="source-row">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2 font-semibold">
            {s.label || humanize(s.source_key)}
            <Badge>{humanize(s.source_key)}</Badge>
            {!s.enabled ? <Badge tone="caution">Paused</Badge> : null}
            <Evidence label={(s.discovery as Rec | undefined)?.verification} />
          </p>
          <p className="text-sm break-all text-ink-2">
            {Object.entries((s.config ?? {}) as Rec).map(([k, v]) => `${humanize(k).toLowerCase()}: ${String(v)}`).join(", ") || "No settings"}
          </p>
          <p className="text-sm" data-testid="source-last">
            {s.last_sync_at ? (
              <>
                Last sync {relTime(s.last_sync_at)} ({fmtDateTime(s.last_sync_at)}): {last.listed ?? s.postings_listed ?? 0} listed, {last.created ?? 0} new, {last.revised ?? 0} changed, {last.expired ?? 0} expired
                {last.complete === false ? ", listing incomplete" : ""}.
              </>
            ) : (
              "Never synced."
            )}
          </p>
          {s.last_error ? (
            <p className="text-sm text-alert" data-testid="source-error">
              Last error{s.last_error_at ? ` ${fmtDateTime(s.last_error_at)}` : ""}: {s.last_error}
            </p>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="primary" onClick={() => sync.mutate()} busy={sync.isPending} disabled={!s.enabled} data-testid="source-sync">
            Sync now
          </Button>
          <Button size="sm" onClick={() => toggle.mutate()} busy={toggle.isPending} data-testid="source-toggle">
            {s.enabled ? "Pause" : "Resume"}
          </Button>
          <ConfirmButton label="Remove" confirmLabel="Remove source" explain={`Stop listing postings from ${s.label || s.source_key}?`} onConfirm={() => remove.mutate()} busy={remove.isPending} testId="source-remove" />
        </div>
      </div>
    </Strip>
  );
}

function Sources() {
  const matrix = useGet<Rec>("/job-sources/matrix");
  const configured = useGet<Rec[]>("/job-sources");
  const [category, setCategory] = useState("");
  const [adding, setAdding] = useState<Rec | null>(null);
  const connect = useAct(() => api.post<Rec>("/job-sources/connect-starters"), { success: (r) => (r.connected ? `${r.connected} employers connected. Their jobs in India arrive within the next hour and are refreshed every 4 hours.` : "All of these employers are already connected.") });
  return (
    <>
      <Section
        title="Sources you have connected"
        className="mt-0"
        lead="Only sources with a documented public feed or an API you are authorised to use can be listed automatically. Everything else arrives through your own alert e-mails, links, pasted text and files."
      >
        <Button className="mb-3" variant="primary" onClick={() => connect.mutate()} busy={connect.isPending} disabled={!matrix.data || matrix.data.mode === "disabled"} data-testid="connect-starters">
          Connect employers automatically
        </Button>
        <QueryState query={configured} what="Your sources" empty={<EmptyState title="No source connected">Choose a source with a public feed in the table below, or import postings under <Link href="/jobs">Discovery</Link>.</EmptyState>}>
          {(rows) => (
            <ul className="flex flex-col gap-2" data-testid="sources-list">
              {rows.map((s) => (
                <SourceRow key={s.id} s={s} />
              ))}
            </ul>
          )}
        </QueryState>
      </Section>
      <Section title="What each source allows" lead="Discovery and applying are recorded separately. No site is scraped, and no login, CAPTCHA or second factor is bypassed.">
        <QueryState query={matrix} what="The capability matrix">
          {(d) => {
            const sources = (d.sources ?? []) as Rec[];
            const cats = [...new Set(sources.map((s) => String(s.category)))];
            return (
              <>
                <Notice tone={d.mode === "live" ? "caution" : "neutral"} className="mb-3" title={`Job feeds on this installation: ${d.mode}`}>
                  {d.mode === "sandbox" ? "Feeds are read from the bundled simulator only." : d.mode === "disabled" ? "No feed is read. Import postings yourself." : "Public feeds of the sources you connect are read."}
                </Notice>
                <DataTable
                  testId="source-matrix"
                  rows={sources.filter((s) => !category || s.category === category)}
                  rowKey={(r) => String(r.key)}
                  caption="Job source capability matrix"
                  searchLabel="Search sources"
                  pageSize={30}
                  filters={<FilterSelect label="Kind" value={category} onChange={setCategory} testId="matrix-category" options={cats.map((c) => ({ value: c, label: humanize(c) }))} />}
                  columns={[
                    {
                      key: "label",
                      header: "Source",
                      value: (r) => `${r.label} ${r.notes}`,
                      cell: (r) => (
                        <>
                          <span className="font-semibold">{r.label}</span>
                          <span className="block text-xs text-ink-2">{r.notes}</span>
                          {r.documentation ? (
                            <a className="text-xs" href={r.documentation} target="_blank" rel="noreferrer noopener">
                              Documentation
                            </a>
                          ) : null}
                        </>
                      ),
                    },
                    {
                      key: "discovery",
                      header: "Finding jobs",
                      value: (r) => ((r.discovery ?? []) as string[]).join(" "),
                      cell: (r) => (
                        <>
                          {((r.discovery ?? []) as string[]).map((m) => METHOD_TEXT[m] ?? humanize(m).toLowerCase()).join(", ")}
                          <span className="block text-xs text-ink-2">Access: {r.discovery_auth}</span>
                          <span className="mt-1 block">
                            <Evidence label={(r.discovery_status as Rec | undefined)?.verification} live={(r.discovery_status as Rec | undefined)?.live_verified} />
                          </span>
                        </>
                      ),
                    },
                    {
                      key: "submission",
                      header: "Applying",
                      value: (r) => r.submission,
                      cell: (r) => (
                        <>
                          {SUBMIT_TEXT[r.submission] ?? humanize(r.submission)}
                          <span className="block text-xs text-ink-2">Access: {r.submission_auth}</span>
                          <span className="mt-1 block">
                            <Evidence label={(r.submission_status as Rec | undefined)?.verification} live={(r.submission_status as Rec | undefined)?.live_verified} />
                          </span>
                        </>
                      ),
                      wide: true,
                    },
                    {
                      key: "sync",
                      header: "Last sync",
                      value: (r) => r.last_sync_at,
                      cell: (r) => (
                        <>
                          {r.last_sync_at ? fmtDateTime(r.last_sync_at) : "Never"}
                          <span className="block text-xs text-ink-2">{r.jobs_imported} posting{r.jobs_imported === 1 ? "" : "s"} imported</span>
                          {r.last_error ? <span className="block text-xs text-alert">Last error: {r.last_error}</span> : null}
                        </>
                      ),
                      wide: true,
                    },
                    {
                      key: "add",
                      header: "Connect",
                      cell: (r) =>
                        r.automated_discovery ? (
                          <Button size="sm" onClick={() => setAdding(r)} data-testid={`source-add-${r.key}`}>
                            Add a feed
                          </Button>
                        ) : (
                          <span className="text-xs text-ink-2">Import by e-mail, link, text or file</span>
                        ),
                    },
                  ]}
                />
                <p className="mt-3 text-sm text-ink-2" data-testid="matrix-legend">
                  {Object.entries((d.legend ?? {}) as Record<string, string>).map(([k, v]) => `${humanize(k)}: ${v}`).join(". ")}. Nothing here is marked live until you run it against the real service yourself.
                </p>
              </>
            );
          }}
        </QueryState>
      </Section>
      {adding ? <AddSource source={adding} onClose={() => setAdding(null)} /> : null}
    </>
  );
}

function Meetings() {
  const meta = useGet<Rec>("/interview/meta", undefined, { staleTime: 600_000 });
  return (
    <Section title="Meeting platforms" className="mt-0" lead="CareerPilot does not join, record or capture a meeting. During a live interview it only works with what you give it, with consent, and it always shows that capture is on.">
      <QueryState query={meta} what="Platform information">
        {(d) => (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm" data-testid="platforms">
                <thead>
                  <tr className="border-b border-rule text-xs text-ink-2">
                    <th className="px-2 py-1 font-semibold">Platform</th>
                    <th className="px-2 py-1 font-semibold">What you can use</th>
                    <th className="px-2 py-1 font-semibold">Captions for candidates</th>
                    <th className="px-2 py-1 font-semibold">Tested here</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries((d.platforms ?? {}) as Record<string, Rec>).map(([key, p]) => (
                    <tr key={key} className="border-b border-rule align-top last:border-0">
                      <td className="px-2 py-1.5 font-semibold">{p.label}</td>
                      <td className="px-2 py-1.5">{((p.inputs ?? []) as string[]).map((i) => INPUT_TEXT[i] ?? humanize(i).toLowerCase()).join(", ")}</td>
                      <td className="px-2 py-1.5">{p.captions_api}</td>
                      <td className="px-2 py-1.5">{p.tested ? <Badge tone="terrain">Tested</Badge> : <Badge>Not tested</Badge>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Notice tone="caution" className="mt-4" title="Screen sharing">
              {d.screen_share_warning}
            </Notice>
            <p className="mt-3 text-sm text-ink-2">
              Speech engines are configured under <Link href="/providers?tab=speech">Providers</Link>. Typing or pasting a question always works.
            </p>
          </>
        )}
      </QueryState>
    </Section>
  );
}

function SignIn() {
  const sso = useGet<Rec[]>("/auth/sso/providers");
  return (
    <Section title="Single sign-on" className="mt-0" lead="Optional sign-in with a Microsoft or Google work account. An identity is linked to your account from Settings, never from an e-mail address alone.">
      <QueryState query={sso} what="Sign-in providers">
        {(rows) => (
          <ul className="flex flex-col gap-2" data-testid="sso-providers">
            {rows.map((p) => (
              <Strip as="li" key={p.provider} tone={p.configured ? "terrain" : "neutral"}>
                <p className="flex flex-wrap items-center gap-2 font-semibold">
                  {humanize(p.provider)}
                  <Badge tone={p.configured ? "terrain" : "neutral"}>{p.configured ? "Configured on this installation" : "Not configured"}</Badge>
                  <Evidence label="untested" />
                </p>
                <p className="text-sm text-ink-2">
                  {p.configured ? (
                    <>
                      Link or unlink your identity under <Link href="/settings?tab=security">Settings, Security</Link>.
                    </>
                  ) : (
                    "The operator sets the client ID and secret in the installation's environment. Until then this option is not offered at sign-in."
                  )}{" "}
                  {p.docs ? (
                    <a href={p.docs} target="_blank" rel="noreferrer noopener">
                      Provider documentation
                    </a>
                  ) : null}
                </p>
              </Strip>
            ))}
          </ul>
        )}
      </QueryState>
    </Section>
  );
}

export default function IntegrationsPage() {
  const [tab, setTab] = useTabParam("sources", TABS);
  return (
    <>
      <PageHeader title="Integrations" lead="What CareerPilot is connected to, what each connection is allowed to do, and how far each has actually been exercised." />
      <Tabs
        label="Integrations"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "sources", label: "Job sources", content: <Sources /> },
          { value: "mail", label: "Mailboxes", content: <Mailboxes /> },
          { value: "meetings", label: "Meeting platforms", content: <Meetings /> },
          { value: "signin", label: "Single sign-on", content: <SignIn /> },
        ]}
      />
    </>
  );
}
