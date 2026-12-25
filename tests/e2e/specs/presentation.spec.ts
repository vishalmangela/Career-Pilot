import { expect, test, type Page, type Response } from "@playwright/test";
import { evidence, note, open, seed, shot, watch } from "./support";

// AT-52: the presentation view (the window a candidate may share) excludes private notes.
// The seed stores a private note with a unique marker on the main application's workspace.

function marker(): string {
  // "PRIVATE-NOTE-7Q4: ..." -> the unique token at the start
  return seed().private_note.split(":")[0];
}

/** Collects the body of every API answer the page receives, so "it is not on screen" cannot hide "it was sent". */
function collectApi(page: Page): { bodies: Array<{ url: string; text: string }>; pending: Promise<void>[] } {
  const bodies: Array<{ url: string; text: string }> = [];
  const pending: Promise<void>[] = [];
  page.on("response", (r: Response) => {
    if (!r.url().includes("/api/") || r.url().includes("/api/events")) return;
    pending.push(
      r
        .text()
        .then((text) => void bodies.push({ url: r.url().replace(/^https?:\/\/[^/]+/, ""), text }))
        .catch(() => undefined),
    );
  });
  return { bodies, pending };
}

test("AT-52 the private note exists in the private workspace (control)", async ({ page }, info) => {
  evidence(info, "sandbox");
  const s = seed();
  const w = watch(page);
  await open(page, `/interviews/${s.application_id}`);
  // find the tab that holds the notes and open it
  const notes = page.getByTestId("private-notes");
  if (!(await notes.isVisible().catch(() => false))) {
    const tabs = page.locator('[role="tab"]');
    for (let i = 0; i < (await tabs.count()); i++) {
      await tabs.nth(i).click();
      if (await notes.isVisible().catch(() => false)) break;
    }
  }
  await expect(notes).toBeVisible();
  await expect(notes).toHaveValue(new RegExp(marker()));
  const full = await page.request.get(`/api/applications/${s.application_id}/workspace`);
  expect(full.ok()).toBe(true);
  expect(JSON.stringify(await full.json())).toContain(marker());
  expect(w.problems).toEqual([]);
});

test("AT-52 presentation view excludes private notes on screen, in the page source and in every API answer", async ({ page }, info) => {
  evidence(info, "sandbox");
  const s = seed();
  const w = watch(page);
  const api = collectApi(page);
  await page.goto(`/present/${s.application_id}`, { waitUntil: "domcontentloaded" });
  const view = page.getByTestId("presentation-view");
  await expect(view).toBeVisible({ timeout: 150_000 });
  await expect(view).toHaveAttribute("data-view", "presentation");
  await expect(page.getByTestId("screen-share-warning")).toBeVisible();
  await expect(page.getByTestId("screen-share-warning")).not.toBeEmpty();
  await page.waitForTimeout(1500);
  await Promise.all(api.pending);

  // 1. nothing of the note is shown
  await expect(page.locator("body")).not.toContainText(marker());
  // 2. nothing of it is in the document, visible or not (attributes, hidden nodes, inlined data)
  expect(await page.content()).not.toContain(marker());
  // 3. nothing of it was sent to this window by the API
  const workspaceCalls = api.bodies.filter((b) => b.url.includes(`/applications/${s.application_id}/workspace`));
  expect(workspaceCalls.length, "the view asked for the workspace").toBeGreaterThan(0);
  for (const b of workspaceCalls) expect(b.url, "only the presentation projection is requested").toContain("view=presentation");
  for (const b of api.bodies) expect(b.text.includes(marker()), `API answer ${b.url} holds the private note`).toBe(false);
  // 4. the projection itself has no notes field and none of the private preparation material
  const projection = (await (await page.request.get(`/api/applications/${s.application_id}/workspace?view=presentation`)).json()) as Record<string, unknown>;
  expect(projection.view).toBe("presentation");
  for (const key of ["private_notes", "notes", "gaps", "research", "company_research", "meeting_link", "interviewers"]) expect(Object.keys(projection), `projection has no "${key}"`).not.toContain(key);
  expect(JSON.stringify(projection)).not.toContain(marker());
  // 5. no application chrome: no navigation, no notifications
  await expect(page.getByTestId("nav-rail")).toHaveCount(0);
  await expect(page.getByTestId("notifications-link")).toHaveCount(0);

  note(info, "api_answers_checked", api.bodies.length);
  note(info, "projection_keys", Object.keys(projection).sort());
  note(info, "screenshot", await shot(page, "presentation", "presentation view"));
  expect(w.problems).toEqual([]);
});

test("AT-52 presentation view with a session shows the panel and still no private notes", async ({ page }, info) => {
  evidence(info, "sandbox");
  const s = seed();
  const w = watch(page);
  const api = collectApi(page);
  await page.goto(`/present/${s.application_id}?session=${s.typed_session_id}`, { waitUntil: "domcontentloaded" });
  await expect(page.getByTestId("presentation-view")).toBeVisible({ timeout: 150_000 });
  await expect(page.getByTestId("interview-panel")).toBeVisible({ timeout: 150_000 });
  // capture state is always in view, also here
  await expect(page.getByTestId("capture-indicator")).toBeVisible();
  await page.waitForTimeout(1500);
  await Promise.all(api.pending);
  await expect(page.locator("body")).not.toContainText(marker());
  expect(await page.content()).not.toContain(marker());
  for (const b of api.bodies) expect(b.text.includes(marker()), `API answer ${b.url} holds the private note`).toBe(false);
  note(info, "api_answers_checked", api.bodies.length);
  expect(w.problems).toEqual([]);
});

test("AT-52 the in-page preview of the presentation view leaves the notes out while they are on the same page", async ({ page }, info) => {
  evidence(info, "sandbox");
  const s = seed();
  const w = watch(page);
  await open(page, `/interviews/${s.application_id}`);
  const toggle = page.getByTestId("presentation-preview-toggle");
  if (!(await toggle.isVisible().catch(() => false))) {
    const tabs = page.locator('[role="tab"]');
    for (let i = 0; i < (await tabs.count()); i++) {
      await tabs.nth(i).click();
      if (await toggle.isVisible().catch(() => false)) break;
    }
  }
  await toggle.click();
  const preview = page.getByTestId("presentation-preview");
  await expect(preview.getByTestId("presentation-view")).toBeVisible({ timeout: 150_000 });
  await expect(page.getByTestId("private-notes")).toHaveValue(new RegExp(marker()));
  await expect(preview).not.toContainText(marker());
  expect(await preview.innerHTML()).not.toContain(marker());
  expect(w.problems).toEqual([]);
});
