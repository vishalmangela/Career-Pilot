"use client";

import { useEffect } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { useTheme } from "@/components/providers";
import { Button } from "@/components/ui/button";
import { QueryState } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Panel } from "@/components/ui/layout";
import { humanize, splitList, type Rec } from "@/lib/utils";

const WEIGHTS = ["mandatory_skills", "experience", "leadership", "technical_fit", "industry", "location", "salary", "certifications"] as const;
const tri = z.enum(["", "yes", "no"]);
const num = z.string().refine((v) => v === "" || !Number.isNaN(Number(v)), "Enter a number.");

const schema = z.object({
  target_roles: z.string(), locations: z.string(), remote_countries: z.string(), international: z.string(), work_authorization: z.string(),
  excluded_employers: z.string(), industries: z.string(), topics: z.string(),
  onsite: z.boolean(), hybrid: z.boolean(), remote: z.boolean(),
  relocation_ok: tri, accepts_contract: tri,
  salary_min: num, salary_currency: z.string().max(8), salary_period: z.enum(["", "year", "month", "day", "hour"]),
  notice_days: num, timezone: z.string().min(1, "Enter a time zone such as Asia/Kolkata."), answer_language: z.string(), theme: z.enum(["system", "light", "dark"]),
  weights: z.record(z.string(), num),
});
type Values = z.infer<typeof schema>;

const triOf = (v: boolean | null | undefined): "" | "yes" | "no" => (v === true ? "yes" : v === false ? "no" : "");
const boolOf = (v: string): boolean | null => (v === "yes" ? true : v === "no" ? false : null);

function toValues(p: Rec): Values {
  return {
    target_roles: (p.target_roles ?? []).join(", "), locations: (p.locations ?? []).join(", "), remote_countries: (p.remote_countries ?? []).join(", "),
    international: (p.international ?? []).join(", "), work_authorization: (p.work_authorization ?? []).join(", "),
    excluded_employers: (p.excluded_employers ?? []).join(", "), industries: (p.industries ?? []).join(", "), topics: (p.topics ?? []).join(", "),
    onsite: (p.work_modes ?? []).includes("onsite"), hybrid: (p.work_modes ?? []).includes("hybrid"), remote: (p.work_modes ?? []).includes("remote"),
    relocation_ok: triOf(p.relocation_ok), accepts_contract: triOf(p.accepts_contract),
    salary_min: p.salary_min === null || p.salary_min === undefined ? "" : String(p.salary_min), salary_currency: p.salary_currency ?? "", salary_period: p.salary_period ?? "",
    notice_days: p.notice_days === null || p.notice_days === undefined ? "" : String(p.notice_days), timezone: p.timezone ?? "", answer_language: p.answer_language ?? "en", theme: p.theme ?? "system",
    weights: Object.fromEntries(WEIGHTS.map((k) => [k, String(p.weights?.[k] ?? 0)])),
  };
}

function PrefsForm({ prefs }: { prefs: Rec }) {
  const theme = useTheme();
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: toValues(prefs) });
  useEffect(() => form.reset(toValues(prefs)), [prefs, form]);
  const save = useAct(
    (v: Values) =>
      api.put("/profile/preferences", {
        target_roles: splitList(v.target_roles), locations: splitList(v.locations), remote_countries: splitList(v.remote_countries), international: splitList(v.international),
        work_authorization: splitList(v.work_authorization), excluded_employers: splitList(v.excluded_employers), industries: splitList(v.industries), topics: splitList(v.topics),
        work_modes: (["onsite", "hybrid", "remote"] as const).filter((m) => v[m]),
        relocation_ok: boolOf(v.relocation_ok), accepts_contract: boolOf(v.accepts_contract),
        salary_min: v.salary_min === "" ? null : Number(v.salary_min), salary_currency: v.salary_currency || null, salary_period: v.salary_period || null,
        notice_days: v.notice_days === "" ? null : Number(v.notice_days), timezone: v.timezone, answer_language: v.answer_language, theme: v.theme,
        weights: Object.fromEntries(WEIGHTS.map((k) => [k, Number(v.weights[k] || 0)])),
      }),
    { success: "Preferences saved. Open postings are scored again with them.", onDone: (_r, v) => theme.setChoice(v.theme) },
  );
  const weights = form.watch("weights");
  const total = WEIGHTS.reduce((n, k) => n + (Number(weights?.[k]) || 0), 0);
  const err = form.formState.errors;
  return (
    <form className="flex flex-col gap-6" onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate data-testid="prefs-form">
      <Panel>
        <h3>What you are looking for</h3>
        <p className="mt-1 mb-4 text-sm text-ink-2">Separate several values with commas.</p>
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Target roles">{(p) => <Input {...p} data-testid="prefs-roles" {...form.register("target_roles")} />}</Field>
          <Field label="Locations">{(p) => <Input {...p} {...form.register("locations")} />}</Field>
          <Field label="Countries for remote work" optional>{(p) => <Input {...p} {...form.register("remote_countries")} />}</Field>
          <Field label="International locations" optional>{(p) => <Input {...p} {...form.register("international")} />}</Field>
          <Field label="Industries" optional>{(p) => <Input {...p} {...form.register("industries")} />}</Field>
          <Field label="Employers to leave out" optional hint="Postings from these employers are hidden and never applied to.">{(p) => <Input {...p} {...form.register("excluded_employers")} />}</Field>
          <fieldset>
            <legend className="text-sm font-semibold">Work mode</legend>
            <div className="mt-1 flex flex-wrap gap-4">
              {(["onsite", "hybrid", "remote"] as const).map((m) => (
                <label key={m} className="flex items-center gap-2 text-base">
                  <input type="checkbox" className="h-5 w-5 accent-(--airway)" {...form.register(m)} />
                  {humanize(m)}
                </label>
              ))}
            </div>
            <p className="mt-1 text-xs text-ink-2">Leave all unticked for no preference.</p>
          </fieldset>
          <div className="grid grid-cols-2 gap-4">
            <Field label="Open to relocating">
              {(p) => (
                <Select {...p} {...form.register("relocation_ok")}>
                  <option value="">Not stated</option>
                  <option value="yes">Yes</option>
                  <option value="no">No</option>
                </Select>
              )}
            </Field>
            <Field label="Open to contract work">
              {(p) => (
                <Select {...p} {...form.register("accepts_contract")}>
                  <option value="">Not stated</option>
                  <option value="yes">Yes</option>
                  <option value="no">No</option>
                </Select>
              )}
            </Field>
          </div>
        </div>
      </Panel>

      <Panel>
        <h3>Terms</h3>
        <p className="mt-1 mb-4 text-sm text-ink-2">Used to check hard requirements in a posting. Leave a field empty rather than guess: an empty value is reported as unknown, never assumed.</p>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Minimum salary" optional error={err.salary_min?.message}>{(p) => <Input {...p} inputMode="decimal" {...form.register("salary_min")} />}</Field>
          <Field label="Currency" optional hint="ISO code, for example INR.">{(p) => <Input {...p} maxLength={8} {...form.register("salary_currency")} />}</Field>
          <Field label="Per">
            {(p) => (
              <Select {...p} {...form.register("salary_period")}>
                <option value="">Not stated</option>
                <option value="year">Year</option>
                <option value="month">Month</option>
                <option value="day">Day</option>
                <option value="hour">Hour</option>
              </Select>
            )}
          </Field>
          <Field label="Notice period in days" optional error={err.notice_days?.message}>{(p) => <Input {...p} inputMode="numeric" {...form.register("notice_days")} />}</Field>
          <Field label="Authorised to work in" className="sm:col-span-2">{(p) => <Input {...p} {...form.register("work_authorization")} />}</Field>
          <Field label="Time zone" error={err.timezone?.message}>{(p) => <Input {...p} {...form.register("timezone")} />}</Field>
          <Field label="Answer language">
            {(p) => (
              <Select {...p} {...form.register("answer_language")}>
                <option value="en">English</option>
                <option value="hi">Hindi</option>
                <option value="mr">Marathi</option>
                <option value="hinglish">Hinglish</option>
              </Select>
            )}
          </Field>
        </div>
      </Panel>

      <Panel>
        <h3>How postings are scored</h3>
        <p className="mt-1 mb-4 text-sm text-ink-2">
          Points for each part of the relevance score. The score is an internal measure of fit with your verified facts, not a hiring probability.
        </p>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {WEIGHTS.map((k) => (
            <Field key={k} label={humanize(k)} error={err.weights?.[k]?.message}>
              {(p) => <Input {...p} inputMode="decimal" className="num" {...form.register(`weights.${k}`)} />}
            </Field>
          ))}
        </div>
        <p className={`mt-3 text-sm ${Math.abs(total - 100) < 0.01 ? "text-ink-2" : "font-semibold text-caution"}`} data-testid="weights-total">
          Total: {total} of 100 points{Math.abs(total - 100) < 0.01 ? "" : ". The server expects the weights to add up to 100."}
        </p>
      </Panel>

      <Panel>
        <h3>Display and topics</h3>
        <div className="mt-3 grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,3fr)]">
          <Field label="Theme">
            {(p) => (
              <Select {...p} {...form.register("theme")}>
                <option value="system">Match this device</option>
                <option value="light">Light</option>
                <option value="dark">Dark</option>
              </Select>
            )}
          </Field>
          <Field label="Topics to prepare" hint="Used when predicting interview questions and choosing which facts to emphasise.">{(p) => <Input {...p} {...form.register("topics")} />}</Field>
        </div>
      </Panel>

      <div className="flex justify-end">
        <Button type="submit" variant="primary" size="lg" busy={save.isPending} data-testid="prefs-save">
          Save preferences
        </Button>
      </div>
    </form>
  );
}

export function PreferencesTab() {
  const q = useGet<Rec>("/profile/preferences");
  return (
    <QueryState query={q} what="Your preferences" lines={6}>
      {(p) => <PrefsForm prefs={p} />}
    </QueryState>
  );
}
