// Runs a frontend test suite and writes its evidence file in the shape scripts/gen_docs.py reads.
//
//   node tests/e2e/tools/evidence.mjs playwright [playwright arguments]   -> tests/evidence/playwright.json
//   node tests/e2e/tools/evidence.mjs vitest [vitest arguments]           -> tests/evidence/vitest.json
//
// The outcome of every test is copied from the runner's own JSON report (kept beside the screenshots as
// tests/evidence/e2e/<suite>.raw.json). Nothing is edited by hand and a failing test stays failed.
// A run with extra arguments (a file, --grep) is recorded with scope "partial"; only a run of the whole
// suite is "full". The process exits with the runner's exit status.
import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
const EVIDENCE = path.join(ROOT, "tests", "evidence");
const rel = (file) => path.relative(ROOT, file).replaceAll("\\", "/");
const plain = (text) => String(text ?? "").replace(/\u001b\[[0-9;]*m/g, "");
const firstLines = (text, max = 400) => plain(text).split(/\r?\n/).map((l) => l.trim()).filter(Boolean).slice(0, 3).join(" | ").slice(0, max);
const acceptance = (title) => [...new Set([...title.matchAll(/\bAT-(\d+)\b/g)].map((m) => Number(m[1])))];
const seconds = (ms) => Math.round(Number(ms ?? 0)) / 1000;

const SUITES = {
  playwright: {
    cwd: path.join(ROOT, "tests", "e2e"),
    cli: ["node_modules/@playwright/test/cli.js", "test"],
    raw: path.join(EVIDENCE, "e2e", "playwright.raw.json"), // written by the json reporter in playwright.config.ts
    shown: "npx playwright test",
    convert: fromPlaywright,
  },
  vitest: {
    cwd: path.join(ROOT, "apps", "web"),
    cli: ["node_modules/vitest/vitest.mjs", "run", "--reporter=default", "--reporter=json", `--outputFile.json=${path.join(EVIDENCE, "e2e", "vitest.raw.json")}`],
    raw: path.join(EVIDENCE, "e2e", "vitest.raw.json"),
    shown: "npx vitest run --reporter=default --reporter=json",
    convert: fromVitest,
  },
};

/** Playwright: suites nest (file, then describe blocks); each spec has one result per project. */
function fromPlaywright(report) {
  const rootDir = report.config?.rootDir ?? path.join(ROOT, "tests", "e2e", "specs");
  const tests = [];
  const walk = (suite, parents) => {
    for (const spec of suite.specs ?? []) {
      for (const t of spec.tests ?? []) {
        const results = t.results ?? [];
        const last = results[results.length - 1];
        const annotations = t.annotations ?? [];
        const title = [...parents, spec.title].join(" › ");
        let outcome = "failed";
        if (t.status === "skipped" || last?.status === "skipped") outcome = "skipped";
        else if (t.status === "expected" && last?.status === "passed") outcome = "passed";
        const row = {
          file: rel(path.resolve(rootDir, spec.file ?? suite.file ?? "")),
          title,
          outcome,
          duration_s: seconds(results.reduce((sum, r) => sum + (r.duration ?? 0), 0)),
          evidence: annotations.find((a) => a.type === "evidence")?.description ?? "sandbox",
          acceptance: acceptance(title),
        };
        if (outcome === "skipped") row.reason = annotations.find((a) => a.type === "skip" || a.type === "fixme")?.description ?? "skipped without a stated reason";
        if (outcome === "failed") row.reason = firstLines(last?.error?.message ?? last?.errors?.[0]?.message ?? `runner status: ${t.status}, result: ${last?.status ?? "none"}`);
        const notes = {};
        for (const a of annotations) {
          if (!a.type?.startsWith("note:")) continue;
          try {
            notes[a.type.slice(5)] = JSON.parse(a.description);
          } catch {
            notes[a.type.slice(5)] = a.description;
          }
        }
        if (Object.keys(notes).length) row.notes = notes;
        tests.push(row);
      }
    }
    for (const child of suite.suites ?? []) walk(child, child.file && child.title === path.basename(child.file) ? parents : [...parents, child.title]);
  };
  for (const top of report.suites ?? []) walk(top, []);
  return { at: report.stats?.startTime ?? null, tests, loadErrors: (report.errors ?? []).map((e) => firstLines(e.message)) };
}

/** Vitest: one entry per file, one assertion result per test; `meta.evidence` is set by the tests that use a fake API. */
function fromVitest(report) {
  const tests = [];
  const loadErrors = [];
  for (const file of report.testResults ?? []) {
    if ((file.assertionResults ?? []).length === 0 && file.status === "failed") loadErrors.push(`${rel(file.name)}: ${firstLines(file.message)}`);
    for (const a of file.assertionResults ?? []) {
      const title = [...(a.ancestorTitles ?? []).filter(Boolean), a.title].join(" › ");
      const outcome = a.status === "passed" ? "passed" : a.status === "failed" ? "failed" : "skipped";
      const row = { file: rel(file.name), title, outcome, duration_s: seconds(a.duration), evidence: a.meta?.evidence ?? "local", acceptance: acceptance(title) };
      if (outcome === "skipped") row.reason = `runner status: ${a.status}`;
      if (outcome === "failed") row.reason = firstLines(a.failureMessages?.[0] ?? "failed without a message");
      tests.push(row);
    }
  }
  return { at: report.startTime ? new Date(report.startTime).toISOString() : null, tests, loadErrors };
}

const [name, ...extra] = process.argv.slice(2);
const suite = SUITES[name];
if (!suite) {
  console.error("usage: node tests/e2e/tools/evidence.mjs playwright|vitest [runner arguments]");
  process.exit(2);
}

fs.mkdirSync(path.dirname(suite.raw), { recursive: true });
fs.rmSync(suite.raw, { force: true }); // a report from an earlier run must never be mistaken for this one
const started = new Date();
const run = spawnSync(process.execPath, [...suite.cli, ...extra], { cwd: suite.cwd, stdio: "inherit", env: process.env });
const exitStatus = run.status ?? (run.signal ? 130 : 1);

if (!fs.existsSync(suite.raw)) {
  console.error(`[evidence] ${name} wrote no report (exit status ${exitStatus}); tests/evidence/${name}.json was left as it was.`);
  process.exit(exitStatus || 1);
}
const converted = suite.convert(JSON.parse(fs.readFileSync(suite.raw, "utf8")));
for (const e of converted.loadErrors) console.error(`[evidence] not run: ${e}`);
const stamp = started.toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
const record = {
  run_id: `${name}-${stamp}-${crypto.randomBytes(3).toString("hex")}`,
  at: converted.at ?? started.toISOString(),
  command: `${[suite.shown, ...extra].join(" ")} (in ${rel(suite.cwd)}, started by: node tests/e2e/tools/evidence.mjs ${[name, ...extra].join(" ")})`,
  exit_status: exitStatus,
  scope: extra.length === 0 ? "full" : "partial",
  venue: "host",
  tests: converted.tests,
};
const target = path.join(EVIDENCE, `${name}.json`);
fs.writeFileSync(target, JSON.stringify(record, null, 2) + "\n");
const counts = record.tests.reduce((c, t) => ({ ...c, [t.outcome]: (c[t.outcome] ?? 0) + 1 }), {});
console.log(`[evidence] ${rel(target)}: ${record.tests.length} tests ${JSON.stringify(counts)}, scope ${record.scope}, exit status ${exitStatus}`);
process.exit(exitStatus);
