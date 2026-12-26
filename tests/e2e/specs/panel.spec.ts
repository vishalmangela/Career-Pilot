import { expect, test, type APIRequestContext, type Page, type Request } from "@playwright/test";
import { AUTH_FILE, PANEL, WEB } from "../tools/session.mjs";
import { evidence, note, seed, shot, watch } from "./support";

// AT-53: the interview panel of the desktop companion, exercised in its browser build
// (apps/desktop, built with `npm --prefix apps/web run desktop:build`, served on 4110 with /api forwarded).
// The page is opened without any cookie: it reaches the API with a desktop access token only, as the
// packaged companion does. The native Tauri shell cannot be linked on this host and is a skipped row.

test.use({
  baseURL: PANEL,
  storageState: { cookies: [], origins: [] },
  viewport: { width: 520, height: 900 },
  trace: "off", // a trace would keep the access token typed into the connection form
});

const ANSWER_TIMEOUT = 200_000;
const Q1 = "How did you reduce cloud costs in your last role?";
const Q2 = "How do you handle a production outage?";

let api: APIRequestContext;
let csrf = "";
let token = "";
let tokenId = "";
const sessions: string[] = [];

test.beforeAll(async ({ playwright }) => {
  api = await playwright.request.newContext({ baseURL: WEB, storageState: AUTH_FILE });
  csrf = ((await (await api.get("/api/auth/me")).json()) as { csrf_token: string }).csrf_token;
  const created = await api.post("/api/auth/tokens", { headers: { "x-csrf-token": csrf }, data: { label: "AT-53 desktop panel", kind: "desktop" } });
  expect(created.ok(), `creating the desktop token: HTTP ${created.status()}`).toBe(true);
  const body = (await created.json()) as { id: string; token: string; kind: string };
  expect(body.kind).toBe("desktop");
  token = body.token;
  tokenId = body.id;
});

test.afterAll(async () => {
  for (const id of sessions) await api.post(`/api/interview/sessions/${id}/state`, { headers: { "x-csrf-token": csrf }, data: { action: "stop" } }).catch(() => undefined);
  if (tokenId) await api.delete(`/api/auth/sessions/${tokenId}`, { headers: { "x-csrf-token": csrf } }).catch(() => undefined);
  await api.dispose();
});

async function newSession(language = "en"): Promise<string> {
  const r = await api.post(`/api/applications/${seed().application_id}/interview/sessions`, { headers: { "x-csrf-token": csrf }, data: { mode: "typed", language } });
  expect(r.ok(), `creating a typed session: HTTP ${r.status()}`).toBe(true);
  const id = ((await r.json()) as { id: string }).id;
  sessions.push(id);
  return id;
}

async function sessionStatus(id: string): Promise<string> {
  const r = await api.get(`/api/interview/sessions/${id}`, { headers: { authorization: `Bearer ${token}` } });
  return ((await r.json()) as { status: string }).status;
}

async function connect(page: Page, sessionId?: string): Promise<void> {
  await page.goto(sessionId ? `/?session=${sessionId}` : "/");
  await expect(page.getByTestId("connect-screen")).toBeVisible();
  await page.getByTestId("connect-token").fill(token);
  await page.getByTestId("connect-submit").click();
  await expect(page.getByTestId("companion")).toBeVisible();
  if (sessionId) await expect(page.getByTestId("interview-panel")).toBeVisible();
}

const isStream = (r: Request) => r.method() === "POST" && r.url().includes("/answer/stream");
type Sent = { text: string; action: string; format: string | null; language: string | null; persona: string | null };

/** Does something that asks for an answer, waits until that answer is complete, returns what was sent. */
async function answered(page: Page, trigger: () => Promise<unknown>): Promise<Sent> {
  const [request] = await Promise.all([page.waitForRequest(isStream, { timeout: 60_000 }), trigger()]);
  const response = await request.response();
  expect(response?.status(), "answer stream status").toBe(200);
  await response?.finished();
  await expect(page.getByTestId("panel-current")).toHaveAttribute("data-state", "complete", { timeout: ANSWER_TIMEOUT });
  await expect(page.getByTestId("answer-text").first()).not.toBeEmpty();
  return request.postDataJSON() as Sent;
}

async function ask(page: Page, question: string): Promise<Sent> {
  await page.getByTestId("panel-question").fill(question);
  const sent = await answered(page, () => page.keyboard.press("Control+Enter"));
  await page.keyboard.press("Escape"); // leave the question box, so single keys are shortcuts again
  await expect(page.getByTestId("panel-question")).not.toBeFocused();
  return sent;
}

const words = async (page: Page) => (await page.getByTestId("answer-text").first().innerText()).trim().split(/\s+/).length;
const panel = (page: Page) => page.getByTestId("interview-panel");
const theme = (page: Page) => page.evaluate(() => document.documentElement.dataset.theme ?? "");

test("AT-53 desktop panel (browser build): connects with an access token only and always shows the capture state", async ({ page, context }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  w.allow(/401.*\/api\/auth\/me/); // the deliberately wrong token below
  w.allow(/console error: Failed to load resource: the server responded with a status of 401/);
  await page.goto("/");
  await expect(page.getByTestId("connect-screen")).toBeVisible();
  await expect(page.getByTestId("visibility-note")).toContainText("does not hide from screen sharing or recording");

  await page.getByTestId("connect-token").fill("cp_not_a_real_token");
  await page.getByTestId("connect-submit").click();
  await expect(page.getByTestId("connect-problem")).toContainText("did not accept this token");

  await page.getByTestId("connect-token").fill(token);
  await page.getByTestId("connect-submit").click();
  await expect(page.getByTestId("session-picker")).toBeVisible();
  await expect(page.getByTestId("companion")).toHaveAttribute("data-shell", "browser");
  expect((await context.cookies()).map((c) => c.name), "the panel holds no session cookie").not.toContain("cp_session");
  const stored = await page.evaluate(() => JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage }));
  expect(stored.includes(token), "the access token is not written to web storage").toBe(false);

  await page.getByTestId("picker-application").selectOption(seed().application_id);
  const [created] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === "POST" && /\/interview\/sessions$/.test(new URL(r.url()).pathname)),
    page.getByTestId("picker-start").click(),
  ]);
  sessions.push(((await created.json()) as { id: string }).id);
  await expect(panel(page)).toBeVisible();
  await expect(panel(page)).toHaveAttribute("data-status", "active");
  await expect(page.getByTestId("companion-role")).not.toBeEmpty();

  const capture = page.getByTestId("capture-indicator");
  await expect(capture).toHaveAttribute("data-capture", "off");
  await expect(capture).toContainText("No audio is being captured");
  await expect(page.getByTestId("visibility-note")).toBeVisible();
  await expect(page.getByTestId("panel-connectivity")).toContainText("Connected");
  await expect(page.getByTestId("panel-provider")).toHaveText("Not answered yet");
  await expect(page.getByTestId("panel-latency")).toHaveText("Measured when an answer finishes");

  // the capture state stays in view when the window is scrolled to its end
  await ask(page, Q1);
  await page.getByTestId("companion-window").scrollIntoViewIfNeeded();
  await page.getByTestId("companion-window").locator("summary").click();
  await expect(page.getByTestId("global-shortcuts-absent")).toContainText("only in the installed Windows companion");
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect(capture).toBeInViewport();
  note(info, "screenshot", await shot(page, "panel", "connected"));
  note(info, "auth", "desktop access token as a bearer header; no cookie in the browser context");
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: answer (Ctrl+Enter), regenerate (button and R), simplify (S) and expand (E), with provider and latency", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);

  // a key typed into the question box is text, not a shortcut
  await page.getByTestId("panel-question").click();
  await page.keyboard.type("r");
  await expect(page.getByTestId("panel-question")).toHaveValue("r");
  await expect(page.getByTestId("panel-empty")).toBeVisible();

  const first = await ask(page, Q1);
  expect(first).toMatchObject({ text: Q1, action: "answer" });
  await expect(page.getByTestId("current-question")).toHaveText(Q1);
  await expect(page.getByTestId("answer-points").first().locator("li").first()).toBeVisible();
  await expect(page.getByTestId("answer-source").first()).not.toBeEmpty();
  await expect(page.getByTestId("panel-provider")).not.toHaveText("Not answered yet");
  await expect(page.getByTestId("panel-latency")).toContainText(/First words .*Short answer .*Full answer/);
  const count: Record<string, number> = { answer: await words(page) };

  const byButton = await answered(page, () => page.getByTestId("panel-regenerate").click());
  expect(byButton).toMatchObject({ text: Q1, action: "regenerate" });
  const byKey = await answered(page, () => page.keyboard.press("r"));
  expect(byKey).toMatchObject({ text: Q1, action: "regenerate" });
  count.regenerate = await words(page);

  const simplifyKey = await answered(page, () => page.keyboard.press("s"));
  expect(simplifyKey).toMatchObject({ text: Q1, action: "simplify" });
  count.simplify = await words(page);
  expect(count.simplify, "the simplified answer is shorter than the first one").toBeLessThan(count.answer);
  const simplifyButton = await answered(page, () => page.getByTestId("panel-simplify").click());
  expect(simplifyButton.action).toBe("simplify");

  const expandKey = await answered(page, () => page.keyboard.press("e"));
  expect(expandKey).toMatchObject({ text: Q1, action: "expand" });
  count.expand = await words(page);
  expect(count.expand, "the expanded answer is longer than the simplified one").toBeGreaterThan(count.simplify);
  await expect(page.getByTestId("answer-expanded").first()).not.toBeEmpty();
  const expandButton = await answered(page, () => page.getByTestId("panel-expand").click());
  expect(expandButton.action).toBe("expand");

  // regenerate, simplify and expand rework the same question: it is not moved to "previous turns"
  await expect(page.getByTestId("current-question")).toHaveText(Q1);
  await expect(page.getByTestId("previous-turns")).toHaveCount(0);
  note(info, "words_in_short_answer", count);
  note(info, "provider", await page.getByTestId("panel-provider").innerText());
  note(info, "latency", await page.getByTestId("panel-latency").innerText());
  note(info, "screenshot", await shot(page, "panel", "answer"));
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: the answer language chosen in the panel is sent with the question", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);
  const language = page.getByTestId("panel-language");
  await expect(language).toHaveValue("en");
  await expect(language.locator("option")).toHaveCount(4);

  const english = await ask(page, Q1);
  expect(english.language).toBe("en");
  await language.selectOption("hi");
  const hindi = await ask(page, Q1);
  expect(hindi.language).toBe("hi");
  await expect(page.getByTestId("answer-text").first()).not.toBeEmpty();
  note(info, "hindi_source_line", await page.getByTestId("answer-source").first().innerText());
  await language.selectOption("hinglish");
  const regenerated = await answered(page, () => page.getByTestId("panel-regenerate").click());
  expect(regenerated).toMatchObject({ action: "regenerate", language: "hinglish" });

  // the format selector is sent the same way
  await page.getByTestId("panel-format").selectOption("star");
  const star = await ask(page, Q2);
  expect(star).toMatchObject({ text: Q2, format: "star", language: "hinglish" });
  note(info, "languages", await language.locator("option").evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value)));
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: text size by keys and buttons, kept after a reload", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);
  const size = () => panel(page).evaluate((el) => getComputedStyle(el).fontSize);
  await expect(panel(page)).toHaveAttribute("data-font", "16");
  expect(await size()).toBe("16px");

  await page.keyboard.press("+");
  await expect(panel(page)).toHaveAttribute("data-font", "18");
  await expect(page.getByTestId("font-size")).toHaveText("18 px");
  expect(await size()).toBe("18px");
  await page.getByTestId("font-larger").click();
  await expect(panel(page)).toHaveAttribute("data-font", "20");
  await page.keyboard.press("-");
  await expect(panel(page)).toHaveAttribute("data-font", "18");
  await page.getByTestId("font-smaller").click();
  await expect(panel(page)).toHaveAttribute("data-font", "16");
  await page.keyboard.press("=");
  await page.keyboard.press("=");
  await expect(panel(page)).toHaveAttribute("data-font", "20");

  // the ends of the range
  for (let i = 0; i < 6; i++) await page.keyboard.press("+");
  await expect(panel(page)).toHaveAttribute("data-font", "24");
  await expect(page.getByTestId("font-larger")).toBeDisabled();
  for (let i = 0; i < 8; i++) await page.keyboard.press("-");
  await expect(panel(page)).toHaveAttribute("data-font", "14");
  await expect(page.getByTestId("font-smaller")).toBeDisabled();
  await page.getByTestId("font-larger").click();
  await page.getByTestId("font-larger").click();
  await page.getByTestId("font-larger").click();
  await expect(panel(page)).toHaveAttribute("data-font", "20");
  expect(await page.evaluate(() => window.localStorage.getItem("cp-panel-font"))).toBe("20");

  await connect(page, id); // a reload: the token is asked for again, the text size is remembered
  await expect(panel(page)).toHaveAttribute("data-font", "20");
  expect(await size()).toBe("20px");
  note(info, "screenshot", await shot(page, "panel", "font-20"));
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: light and dark theme by key (T) and by button", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);
  const background = () => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor);
  expect(await theme(page)).toBe("light");
  const light = await background();
  await expect(page.getByTestId("panel-theme")).toHaveText("Dark theme");

  await page.keyboard.press("t");
  await expect.poll(() => theme(page)).toBe("dark");
  await expect(page.getByTestId("panel-theme")).toHaveText("Light theme");
  const dark = await background();
  expect(dark, "the page background changes with the theme").not.toBe(light);
  note(info, "screenshot_dark", await shot(page, "panel", "dark"));

  await page.getByTestId("panel-theme").click();
  await expect.poll(() => theme(page)).toBe("light");
  expect(await background()).toBe(light);
  await page.keyboard.press("T");
  await expect.poll(() => theme(page)).toBe("dark");
  expect(await page.evaluate(() => window.localStorage.getItem("cp-theme"))).toBe("dark");
  note(info, "backgrounds", { light, dark });
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: pause and resume by key (P) and by button; a paused session takes no question", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);
  await ask(page, Q1);

  await page.keyboard.press("p");
  await expect(panel(page)).toHaveAttribute("data-status", "paused");
  await expect(page.getByTestId("session-status")).toHaveText("Paused");
  await expect(page.getByText("Nothing is listened to, read or answered until you resume.")).toBeVisible();
  await expect(page.getByTestId("panel-question")).toBeDisabled();
  await expect(page.getByTestId("panel-regenerate")).toBeDisabled();
  await expect(page.getByTestId("capture-indicator")).toBeVisible();
  expect(await sessionStatus(id), "the server holds the paused state").toBe("paused");

  // shortcuts that would ask for an answer do nothing while paused
  let asked = 0;
  page.on("request", (r) => {
    if (isStream(r)) asked += 1;
  });
  await page.keyboard.press("r");
  await page.keyboard.press("e");
  await page.waitForTimeout(1500);
  expect(asked, "no answer is requested while paused").toBe(0);

  await page.keyboard.press("P");
  await expect(panel(page)).toHaveAttribute("data-status", "active");
  await expect(page.getByTestId("session-status")).toHaveText("Active");
  expect(await sessionStatus(id)).toBe("active");

  await page.getByTestId("panel-pause").click();
  await expect(panel(page)).toHaveAttribute("data-status", "paused");
  note(info, "screenshot_paused", await shot(page, "panel", "paused"));
  await page.getByTestId("panel-resume").click();
  await expect(panel(page)).toHaveAttribute("data-status", "active");
  await expect(page.getByTestId("panel-question")).toBeEnabled();
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: clear by key (C) and by button removes the question, the answer and earlier turns", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);
  await ask(page, Q1);
  await ask(page, Q2);
  await expect(page.getByTestId("current-question")).toHaveText(Q2);
  await expect(page.getByTestId("previous-turns").locator("li")).toHaveCount(1);
  await expect(page.getByTestId("previous-turns")).toContainText(Q1);

  const clearSent = page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith(`/interview/sessions/${id}/state`));
  await page.keyboard.press("c");
  expect((await clearSent).postDataJSON()).toEqual({ action: "clear" });
  await expect(page.getByTestId("panel-empty")).toBeVisible();
  await expect(page.getByTestId("current-question")).toHaveCount(0);
  await expect(page.getByTestId("answer")).toHaveCount(0);
  await expect(page.getByTestId("previous-turns")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText(Q1);
  await expect(page.getByTestId("panel-regenerate")).toBeDisabled();
  await expect(panel(page)).toHaveAttribute("data-status", "active");

  await ask(page, Q1);
  await page.getByTestId("panel-clear").click();
  await expect(page.getByTestId("panel-empty")).toBeVisible();
  await expect(page.locator("body")).not.toContainText(Q1);
  note(info, "screenshot", await shot(page, "panel", "cleared"));
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 desktop panel: shortcut list (?), single keys switched off, host actions, focus (/) and stop (Shift+S)", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const id = await newSession();
  await connect(page, id);

  await page.keyboard.press("?");
  const list = page.getByTestId("shortcut-list");
  await expect(list).toBeVisible();
  await expect(list.locator("tr")).toHaveCount(12);
  for (const text of ["Pause, or resume when paused", "Regenerate the answer", "Simplify the answer", "Expand the answer", "Clear the panel", "Larger or smaller text", "Switch between light and dark"]) await expect(list).toContainText(text);
  note(info, "screenshot_shortcuts", await shot(page, "panel", "shortcuts"));

  // with the list open, and after switching single keys off, a single key does nothing
  await page.keyboard.press("t");
  expect(await theme(page)).toBe("light");
  await page.getByTestId("shortcuts-toggle").uncheck();
  expect(await page.evaluate(() => window.localStorage.getItem("cp-panel-shortcuts"))).toBe("off");
  await page.keyboard.press("Escape");
  await expect(list).toHaveCount(0);
  await page.locator("body").click({ position: { x: 5, y: 5 } });
  await page.keyboard.press("t");
  await page.keyboard.press("+");
  await page.waitForTimeout(500);
  expect(await theme(page)).toBe("light");
  await expect(panel(page)).toHaveAttribute("data-font", "16");

  // what the shell sends for a global shortcut still works: it is a deliberate key combination
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("cp-panel-action", { detail: "larger" })));
  await expect(panel(page)).toHaveAttribute("data-font", "18");
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("cp-panel-action", { detail: "theme" })));
  await expect.poll(() => theme(page)).toBe("dark");
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("cp-panel-action", { detail: "pause" })));
  await expect(panel(page)).toHaveAttribute("data-status", "paused");
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("cp-panel-action", { detail: "pause" })));
  await expect(panel(page)).toHaveAttribute("data-status", "active");
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("cp-panel-action", { detail: "not-an-action" })));

  // single keys on again
  await page.getByTestId("panel-shortcuts").click();
  await page.getByTestId("shortcuts-toggle").check();
  await page.keyboard.press("Escape");
  await expect(list).toHaveCount(0);
  await page.locator("body").click({ position: { x: 5, y: 5 } });
  await page.keyboard.press("t");
  await expect.poll(() => theme(page)).toBe("light");

  await page.keyboard.press("/");
  await expect(page.getByTestId("panel-question")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("panel-question")).not.toBeFocused();

  await page.keyboard.press("Shift+S");
  await expect(panel(page)).toHaveAttribute("data-status", "ended");
  await expect(page.getByTestId("session-status")).toHaveText("Ended");
  await expect(page.getByTestId("panel-question")).toBeDisabled();
  await expect(page.getByTestId("panel-stop")).toBeDisabled();
  await expect(page.getByTestId("capture-indicator")).toBeVisible();
  expect(await sessionStatus(id), "the server holds the ended state").toBe("ended");
  note(info, "screenshot_ended", await shot(page, "panel", "ended"));
  expect(w.problems, w.problems.join("\n")).toEqual([]);
});

test("AT-53 native Tauri shell: packaged window, system-wide shortcuts and credential store", async ({}, info) => {
  evidence(info, "local");
  note(info, "what_is_not_covered", "compiling apps/desktop/src-tauri, the system-wide Ctrl+Alt shortcuts, the HTTP plugin and the credential store; the panel itself is covered by the browser-build tests in this file");
  test.skip(true, "the native shell was not built: the MSVC build tools and the Windows SDK are not installed on this host (B-01)");
});
