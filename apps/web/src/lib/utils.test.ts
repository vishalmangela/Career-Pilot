import { describe, expect, test } from "vitest";
import { fmtBytes, fmtDate, fmtDateTime, fmtMoney, fmtMs, fmtNumber, fmtPct, fmtRange, fmtTime, humanize, plural, relTime, safeNext, shortHash, splitList, toneFor } from "./utils";

// Numbers are formatted in the machine's locale. Expected values that depend on it are built with the
// same Intl call, so the tests check the rule (digits, units, empty values), not one country's separators.
const n = (value: number, digits = 0) => new Intl.NumberFormat(undefined, { maximumFractionDigits: digits, minimumFractionDigits: 0 }).format(value);

describe("empty values are said in words, never shown as 0 or NaN", () => {
  test.each([null, undefined, Number.NaN])("numbers: %s", (v) => {
    expect(fmtNumber(v)).toBe("n/a");
    expect(fmtPct(v)).toBe("no data");
    expect(fmtMoney(v, "INR")).toBe("not stated");
  });

  test("dates, durations and sizes", () => {
    expect(fmtDate(null)).toBe("not set");
    expect(fmtDate("")).toBe("not set");
    expect(fmtDate("not a date")).toBe("not set");
    expect(fmtDateTime(undefined, "no time set")).toBe("no time set");
    expect(fmtTime("garbage")).toBe("");
    expect(relTime(null)).toBe("never");
    expect(fmtMs(null)).toBe("not measured");
    expect(fmtMs(undefined, "")).toBe("");
    expect(fmtBytes(null)).toBe("n/a");
    expect(fmtRange(null, undefined)).toBe("not stated");
    expect(shortHash(null)).toBe("none");
    expect(humanize(null)).toBe("");
  });
});

describe("numbers", () => {
  test("fmtNumber keeps at most the digits asked for and no trailing zeros", () => {
    expect(fmtNumber(12)).toBe("12");
    expect(fmtNumber(12.6)).toBe(n(13));
    expect(fmtNumber(12.345, 2)).toBe(n(12.35, 2));
    expect(fmtNumber(12.5, 2)).toBe(n(12.5, 2));
    expect(fmtNumber(0)).toBe("0");
  });

  test("fmtPct turns a share into a percentage; zero is a value, not 'no data'", () => {
    expect(fmtPct(0)).toBe("0%");
    expect(fmtPct(0.5)).toBe("50%");
    expect(fmtPct(1)).toBe("100%");
    expect(fmtPct(0.125, 1)).toBe(`${n(12.5, 1)}%`);
  });

  test("fmtMoney spells the currency code and does not invent precision", () => {
    expect(fmtMoney(45, "USD")).toBe("USD 45");
    expect(fmtMoney(0.5, "USD")).toBe(`USD ${n(0.5, 2)}`);
    expect(fmtMoney(2500000.4, "INR")).toBe(`INR ${n(2500000)}`);
    expect(fmtMoney(120, null)).toBe("120");
    expect(fmtMoney(0, "INR")).toBe("INR 0");
  });

  test("fmtRange shows one figure, or both ends, with the period", () => {
    expect(fmtRange(40, 60, "USD", "hour")).toBe("USD 40 to 60 per hour");
    expect(fmtRange(50, 50, "USD")).toBe("USD 50");
    expect(fmtRange(null, 70, "USD", "hour")).toBe("USD 70 per hour");
    expect(fmtRange(30, null, null)).toBe("30");
  });

  test("fmtBytes and fmtMs choose the unit", () => {
    expect(fmtBytes(0)).toBe("0 B");
    expect(fmtBytes(1023)).toBe("1023 B");
    expect(fmtBytes(2048)).toBe("2 KB");
    expect(fmtBytes(5 * 1024 * 1024)).toBe("5 MB");
    expect(fmtBytes(1.5 * 1024 * 1024)).toBe(`${n(1.5, 1)} MB`);
    expect(fmtMs(0)).toBe("0 ms");
    expect(fmtMs(328.4)).toBe("328 ms");
    expect(fmtMs(999)).toBe("999 ms");
    expect(fmtMs(1000)).toBe("1 s");
    expect(fmtMs(4700)).toBe(`${n(4.7, 1)} s`);
  });

  test("plural", () => {
    expect(plural(1, "application")).toBe("1 application");
    expect(plural(0, "application")).toBe("0 applications");
    expect(plural(2, "reply", "replies")).toBe("2 replies");
  });
});

describe("dates", () => {
  const now = new Date("2026-12-25T12:00:00Z");

  test("relTime speaks about the recent past and the near future", () => {
    expect(relTime(new Date(now.getTime() - 20_000), now)).toBe("just now");
    expect(relTime(new Date(now.getTime() + 20_000), now)).toBe("just now");
    expect(relTime(new Date(now.getTime() - 50_000), now)).toBe("1 minute ago");
    expect(relTime(new Date(now.getTime() - 5 * 60_000), now)).toBe("5 minutes ago");
    expect(relTime(new Date(now.getTime() + 2 * 3_600_000), now)).toBe("in 2 hours");
    expect(relTime(new Date(now.getTime() - 3 * 86_400_000), now)).toBe("3 days ago");
    expect(relTime("2026-12-26T12:00:00Z", now)).toBe("in 1 day");
  });

  test("relTime gives the date itself when it is more than 30 days away", () => {
    const far = new Date(now.getTime() - 45 * 86_400_000);
    expect(relTime(far, now)).toBe(fmtDate(far));
    expect(relTime(far, now)).toMatch(/2026/);
  });

  test("dates accept ISO text, numbers and Date objects alike", () => {
    const iso = "2026-03-14T09:30:00Z";
    expect(fmtDate(iso)).toBe(fmtDate(new Date(iso)));
    expect(fmtDate(Date.parse(iso))).toBe(fmtDate(iso));
    expect(fmtDate(iso)).toMatch(/2026/);
    expect(fmtDateTime(iso)).toContain(fmtDate(iso).split(" ")[0]);
    expect(fmtTime(iso)).toMatch(/\d{1,2}.\d{2}/);
  });
});

describe("words", () => {
  test("humanize turns API keys into labels and keeps known abbreviations", () => {
    expect(humanize("resume_generated")).toBe("Resume generated");
    expect(humanize("ats_score")).toBe("ATS score");
    expect(humanize("mfa.enabled")).toBe("MFA enabled");
    expect(humanize("needs-verification")).toBe("Needs verification");
    expect(humanize("export_xlsx")).toBe("Export Excel");
    expect(humanize("STAR")).toBe("Star");
    expect(humanize("  spaced__out  ")).toBe("Spaced out");
  });

  test("shortHash shortens long values only", () => {
    expect(shortHash("abc")).toBe("abc");
    expect(shortHash("0123456789abcdef")).toBe("0123456789ab…");
    expect(shortHash("0123456789abcdef", 4)).toBe("0123…");
  });

  test("splitList accepts commas and new lines and drops blanks", () => {
    expect(splitList("AWS, Azure\nFinOps,, \n  Kubernetes ")).toEqual(["AWS", "Azure", "FinOps", "Kubernetes"]);
    expect(splitList("  ")).toEqual([]);
  });

  test("toneFor maps a status to a tone and anything unknown to neutral", () => {
    expect(toneFor("verified")).toBe("terrain");
    expect(toneFor("PENDING")).toBe("clearance");
    expect(toneFor("failed")).toBe("alert");
    expect(toneFor("sandbox")).toBe("caution");
    expect(toneFor("something-new")).toBe("neutral");
    expect(toneFor(null)).toBe("neutral");
  });
});

describe("safeNext: the address to return to after signing in", () => {
  test.each(["/jobs", "/applications/123?tab=notes", "/"])("keeps a path of this site: %s", (p) => {
    expect(safeNext(p)).toBe(p);
  });

  test.each(["https://evil.example/login", "//evil.example", "/\\evil.example", "javascript:alert(1)", "jobs", "", null, undefined])("refuses anything else: %s", (p) => {
    expect(safeNext(p)).toBe("/");
  });
});
