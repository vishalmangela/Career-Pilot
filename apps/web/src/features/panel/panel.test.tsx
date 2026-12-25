import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import { Providers } from "@/components/providers";
import { api } from "@/lib/api/client";
import { fakeFetch, json, labelAsMock, problem, sse, type Call } from "@/test/server";
import { FONT_KEY, InterviewPanel, PANEL_ACTION_EVENT, SHORTCUTS, SHORTCUTS_KEY } from "./panel";

labelAsMock();

const SESSION = "/api/interview/sessions/s1";
const STREAM = `${SESSION}/answer/stream`;
const STATE = `${SESSION}/state`;
const Q1 = "How did you reduce cloud costs?";
const Q2 = "How do you handle an outage?";

const META = {
  formats: [{ key: "short_60_75", label: "Short (60-75 words)" }, { key: "star", label: "STAR" }],
  languages: [{ key: "en", label: "English" }, { key: "hi", label: "Hindi" }],
  personas: [{ key: "engineer" }, { key: "delivery" }],
};

const view = (status: string) => ({
  id: "s1", application_id: "a1", mode: "typed", status, history_enabled: false,
  config: { persona: "delivery", language: "en", answer_format: null },
  capture: { active: false, source: "manual", indicator: "Capture is off" },
  storage: "Nothing said in this session is stored",
  latency: { first_token: { n: 0, p50: null, p95: null, target_ms: 2000, misses: 0 } },
});

type Asked = { text: string; action: string; format: string | null; language: string | null; persona: string | null };

function answer(generation: number, asked: Asked) {
  const tag = { session_id: "s1", application_id: "a1", generation, turn_no: generation };
  return [
    { ...tag, type: "talking_point", text: "Start with visibility", question: asked.text },
    { ...tag, type: "summary", text: `${asked.action} answer ${generation} in ${asked.language}`, format: asked.format ?? "star", labels: [], word_count: 5 },
    { ...tag, type: "expanded", text: "More detail." },
    { ...tag, type: "follow_ups", items: ["How do you forecast spend?"] },
    { ...tag, type: "done", source: "general_knowledge", uncertainty: "", keywords: ["tagging", "showback"], model: { used: false, reason: "model_not_enabled_for_capability" } },
    { ...tag, type: "end", latency_ms: { first_token: 900, concise: 1800, expanded: 2500 }, targets_ms: { first_token: 2000, concise: 4000, expanded: 8000 }, misses: [] },
  ];
}

/** A fake of the four endpoints the panel uses. The session status changes the way the API changes it. */
function serve(initial = "active") {
  let status = initial;
  let generation = 0;
  const override: Array<(call: Call, generation: number) => Response> = [];
  const f = fakeFetch((c) => {
    if (c.method === "GET" && c.path === SESSION) return status === "missing" ? problem(404, "not_found", "That session does not exist.") : json(view(status));
    if (c.method === "GET" && c.path === "/api/interview/meta") return json(META);
    if (c.method === "POST" && c.path === STATE) {
      const action = (c.body as { action: string }).action;
      status = action === "pause" ? "paused" : action === "stop" ? "ended" : action === "resume" ? "active" : status;
      return json(view(status));
    }
    if (c.method === "POST" && c.path === STREAM) {
      generation += 1;
      const custom = override.shift();
      return custom ? custom(c, generation) : sse(answer(generation, c.body as Asked));
    }
    return problem(404, "not_found", `no fake for ${c.method} ${c.path}`);
  });
  api.setToken(null);
  api.configure({ fetch: f.fetch });
  return { ...f, override, asked: () => f.of("POST", STREAM).map((c) => c.body as Asked), states: () => f.of("POST", STATE).map((c) => (c.body as { action: string }).action) };
}

async function mount() {
  const user = userEvent.setup();
  render(
    <Providers>
      <InterviewPanel sessionId="s1" />
    </Providers>,
  );
  const panel = await screen.findByTestId("interview-panel");
  await waitFor(() => expect(screen.getByTestId("panel-language")).toHaveValue("en"));
  return { user, panel };
}

const current = () => screen.getByTestId("panel-current");
const complete = () => waitFor(() => expect(current()).toHaveAttribute("data-state", "complete"));

/** Type a question, answer it with Ctrl+Enter, wait for the answer, leave the box. */
async function ask(user: ReturnType<typeof userEvent.setup>, question: string, nth: number, s: ReturnType<typeof serve>) {
  await user.click(screen.getByTestId("panel-question"));
  await user.paste(question);
  await user.keyboard("{Control>}{Enter}{/Control}");
  await waitFor(() => expect(s.asked()).toHaveLength(nth));
  await complete();
  await user.keyboard("{Escape}");
  expect(screen.getByTestId("panel-question")).not.toHaveFocus();
}

beforeEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe("InterviewPanel: what is always on screen", () => {
  test("capture state, session status, connection, and an empty panel before the first question", async () => {
    serve();
    const { panel } = await mount();
    expect(panel).toHaveAttribute("data-status", "active");
    const capture = screen.getByTestId("capture-indicator");
    expect(capture).toHaveAttribute("data-capture", "off");
    expect(capture).toHaveTextContent("Capture is off. No audio is being captured.");
    expect(capture).toHaveAttribute("role", "status");
    expect(screen.getByTestId("session-status")).toHaveTextContent("Active");
    expect(panel).toHaveTextContent("Typed session. Nothing said in this session is stored.");
    expect(screen.getByTestId("panel-empty")).toBeInTheDocument();
    expect(screen.getByTestId("panel-provider")).toHaveTextContent("Not answered yet");
    expect(screen.getByTestId("panel-latency")).toHaveTextContent("Measured when an answer finishes");
    await waitFor(() => expect(screen.getByTestId("panel-connectivity")).toHaveTextContent(/^Connected, .* round trip$/));
    for (const id of ["panel-ask", "panel-regenerate", "panel-simplify", "panel-expand"]) expect(screen.getByTestId(id)).toBeDisabled();
    expect(screen.getByTestId("panel-clear")).toBeEnabled();
    expect(screen.queryByTestId("listen-controls")).not.toBeInTheDocument(); // a typed session never offers audio capture
  });

  test("a session that cannot be loaded says so and offers a retry", async () => {
    serve("missing");
    render(
      <Providers>
        <InterviewPanel sessionId="s1" />
      </Providers>,
    );
    const error = await screen.findByTestId("error-state");
    expect(error).toHaveTextContent("This session could not be loaded.");
    expect(error).toHaveTextContent("That session does not exist.");
    expect(screen.queryByTestId("interview-panel")).not.toBeInTheDocument();
  });
});

describe("InterviewPanel: answers", () => {
  test("Ctrl+Enter asks; talking points, answer, detail, keywords, follow-ups, provider and latency are shown", async () => {
    const s = serve();
    const { user } = await mount();
    await ask(user, Q1, 1, s);
    expect(s.asked()[0]).toEqual({ text: Q1, action: "answer", format: null, language: "en", persona: "delivery" });
    expect(screen.getByTestId("panel-question")).toHaveValue("");
    expect(screen.getByTestId("current-question")).toHaveTextContent(Q1);
    expect(within(screen.getByTestId("answer-points")).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Start with visibility"]);
    expect(screen.getByTestId("answer-text")).toHaveTextContent("answer answer 1 in en");
    expect(screen.getByTestId("answer-expanded")).toHaveTextContent("More detail.");
    expect(screen.getByTestId("answer-source")).toHaveTextContent("General knowledge, not your own experience.");
    expect(screen.getByTestId("answer-keywords")).toHaveTextContent("tagging");
    expect(screen.getByTestId("answer-followups")).toHaveTextContent("How do you forecast spend?");
    expect(screen.getByTestId("panel-provider")).toHaveTextContent("Composed on the server from your material. No model call.");
    expect(screen.getByTestId("panel-latency")).toHaveTextContent("First words 900 ms (target 2 s), Short answer 1.8 s (target 4 s), Full answer 2.5 s (target 8 s)");
    expect(current()).toHaveAttribute("data-generation", "1");
  });

  test("R, S and E rework the same question; S and E keep the format of the answer on screen", async () => {
    const s = serve();
    const { user } = await mount();
    await ask(user, Q1, 1, s);
    await user.keyboard("r");
    await screen.findByText("regenerate answer 2 in en");
    await user.keyboard("s");
    await screen.findByText("simplify answer 3 in en");
    await user.keyboard("E");
    await screen.findByText("expand answer 4 in en");
    await complete();
    expect(s.asked().map((a) => [a.text, a.action, a.format])).toEqual([[Q1, "answer", null], [Q1, "regenerate", null], [Q1, "simplify", "star"], [Q1, "expand", "star"]]);
    expect(screen.getByTestId("current-question")).toHaveTextContent(Q1);
    expect(screen.queryByTestId("previous-turns")).not.toBeInTheDocument();
  });

  test("the buttons do the same as the keys, and a follow-up can be asked with one click", async () => {
    const s = serve();
    const { user } = await mount();
    await ask(user, Q1, 1, s);
    await user.click(screen.getByTestId("panel-regenerate"));
    await screen.findByText("regenerate answer 2 in en");
    await user.click(screen.getByTestId("panel-simplify"));
    await screen.findByText("simplify answer 3 in en");
    await user.click(screen.getByTestId("panel-expand"));
    await screen.findByText("expand answer 4 in en");
    await complete();
    await user.click(screen.getByRole("button", { name: "How do you forecast spend?" }));
    await screen.findByText("answer answer 5 in en");
    expect(s.asked().map((a) => a.action)).toEqual(["answer", "regenerate", "simplify", "expand", "answer"]);
    expect(s.asked()[4].text).toBe("How do you forecast spend?");
    expect(within(screen.getByTestId("previous-turns")).getAllByRole("listitem")).toHaveLength(1);
  });

  test("letters typed into the question box are text, not shortcuts", async () => {
    const s = serve();
    const { user } = await mount();
    await ask(user, Q1, 1, s);
    await user.click(screen.getByTestId("panel-question"));
    await user.keyboard("rsec+t?");
    expect(screen.getByTestId("panel-question")).toHaveValue("rsec+t?");
    expect(s.asked()).toHaveLength(1);
    expect(s.states()).toEqual([]);
    expect(screen.getByTestId("interview-panel")).toHaveAttribute("data-font", "16");
    expect(screen.queryByTestId("shortcut-list")).not.toBeInTheDocument();
  });

  test("the chosen language, format and persona are sent with the question", async () => {
    const s = serve();
    const { user } = await mount();
    await user.selectOptions(screen.getByTestId("panel-language"), "hi");
    await user.selectOptions(screen.getByTestId("panel-format"), "short_60_75");
    await user.selectOptions(screen.getByTestId("panel-persona"), "engineer");
    await ask(user, Q1, 1, s);
    expect(s.asked()[0]).toEqual({ text: Q1, action: "answer", format: "short_60_75", language: "hi", persona: "engineer" });
    await screen.findByText("answer answer 1 in hi");
  });

  test("a late event from an older stream is counted and never shown as the current answer", async () => {
    const s = serve();
    s.override.push(() => {
      const now = { session_id: "s1", application_id: "a1", generation: 7, turn_no: 3 };
      return sse([
        { ...now, type: "talking_point", text: "Current point", question: Q1 },
        { ...now, generation: 6, type: "summary", text: "OLD ANSWER FROM AN EARLIER QUESTION" },
        { ...now, session_id: "another-session", type: "summary", text: "ANSWER OF ANOTHER SESSION" },
        { ...now, type: "summary", text: "Current answer", format: "star", labels: [], word_count: 2 },
        { ...now, type: "end", latency_ms: {}, targets_ms: {}, misses: [] },
      ]);
    });
    const { user } = await mount();
    await ask(user, Q1, 1, s);
    expect(screen.getByTestId("answer-text")).toHaveTextContent("Current answer");
    expect(document.body).not.toHaveTextContent("OLD ANSWER");
    expect(document.body).not.toHaveTextContent("ANOTHER SESSION");
    expect(screen.getByTestId("panel-dropped")).toHaveTextContent("2 late update(s) from an earlier question were ignored.");
    expect(current()).toHaveAttribute("data-generation", "7");
  });

  test("an answer the server could not produce is reported; the notice can be dismissed", async () => {
    const s = serve();
    s.override.push(() => problem(503, "provider_unavailable", "No provider could answer.", { correlation_id: "cid-5" }));
    const { user } = await mount();
    await user.click(screen.getByTestId("panel-question"));
    await user.paste(Q1);
    await user.keyboard("{Control>}{Enter}{/Control}");
    await waitFor(() => expect(current()).toHaveAttribute("data-state", "failed"));
    expect(current()).toHaveTextContent("The answer could not be produced: No provider could answer.");
    expect(screen.queryByTestId("answer")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("button", { name: "Dismiss" })).not.toBeInTheDocument();
  });
});

describe("InterviewPanel: pause, clear, stop", () => {
  test("P pauses and resumes; a paused session takes no question and no rework", async () => {
    const s = serve();
    const { user, panel } = await mount();
    await ask(user, Q1, 1, s);
    await user.keyboard("p");
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "paused"));
    expect(screen.getByTestId("session-status")).toHaveTextContent("Paused");
    expect(panel).toHaveTextContent("Nothing is listened to, read or answered until you resume.");
    expect(screen.getByTestId("panel-question")).toBeDisabled();
    for (const id of ["panel-ask", "panel-regenerate", "panel-simplify", "panel-expand"]) expect(screen.getByTestId(id)).toBeDisabled();
    expect(screen.getByTestId("capture-indicator")).toHaveAttribute("data-capture", "off");
    await user.keyboard("rse");
    expect(s.asked()).toHaveLength(1);

    await user.keyboard("P");
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "active"));
    await user.click(screen.getByTestId("panel-pause"));
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "paused"));
    await user.click(screen.getByTestId("panel-resume"));
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "active"));
    expect(s.states()).toEqual(["pause", "resume", "pause", "resume"]);
  });

  test("C clears the question, the answer and the earlier turns from the window", async () => {
    const s = serve();
    const { user } = await mount();
    await ask(user, Q1, 1, s);
    await ask(user, Q2, 2, s);
    expect(screen.getByTestId("current-question")).toHaveTextContent(Q2);
    expect(screen.getByTestId("previous-turns")).toHaveTextContent(Q1);
    await user.keyboard("c");
    await waitFor(() => expect(s.states()).toEqual(["clear"]));
    expect(screen.getByTestId("panel-empty")).toBeInTheDocument();
    expect(screen.queryByTestId("answer")).not.toBeInTheDocument();
    expect(screen.queryByTestId("previous-turns")).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(Q1);
    expect(document.body).not.toHaveTextContent(Q2);
    expect(screen.getByTestId("panel-regenerate")).toBeDisabled();
    expect(screen.getByTestId("interview-panel")).toHaveAttribute("data-status", "active");

    await ask(user, Q1, 3, s);
    await user.click(screen.getByTestId("panel-clear"));
    await waitFor(() => expect(s.states()).toEqual(["clear", "clear"]));
    expect(screen.getByTestId("panel-empty")).toBeInTheDocument();
  });

  test("Shift+S stops the session; afterwards nothing can be asked and the capture state is still shown", async () => {
    const s = serve();
    const { user, panel } = await mount();
    await ask(user, Q1, 1, s);
    await user.keyboard("{Shift>}S{/Shift}");
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "ended"));
    expect(s.states()).toEqual(["stop"]);
    expect(screen.getByTestId("session-status")).toHaveTextContent("Ended");
    expect(panel).toHaveTextContent("This session has ended");
    for (const id of ["panel-question", "panel-ask", "panel-regenerate", "panel-clear", "panel-stop", "panel-pause"]) expect(screen.getByTestId(id)).toBeDisabled();
    expect(screen.getByTestId("capture-indicator")).toHaveTextContent("No audio is being captured.");
    await user.keyboard("rpc");
    expect(s.asked()).toHaveLength(1);
    expect(s.states()).toEqual(["stop"]);
  });
});

describe("InterviewPanel: text size, theme, shortcuts", () => {
  test("+ and - and the buttons change the text size within its range and remember it", async () => {
    serve();
    const { user, panel } = await mount();
    expect(panel).toHaveStyle({ fontSize: "16px" });
    await user.keyboard("+");
    expect(panel).toHaveAttribute("data-font", "18");
    expect(panel).toHaveStyle({ fontSize: "18px" });
    expect(screen.getByTestId("font-size")).toHaveTextContent("18 px");
    expect(window.localStorage.getItem(FONT_KEY)).toBe("18");
    await user.keyboard("=");
    expect(panel).toHaveAttribute("data-font", "20");
    await user.keyboard("-");
    await user.click(screen.getByTestId("font-smaller"));
    expect(panel).toHaveAttribute("data-font", "16");
    await user.click(screen.getByTestId("font-larger"));
    expect(panel).toHaveAttribute("data-font", "18");
    await user.keyboard("------");
    expect(panel).toHaveAttribute("data-font", "14");
    expect(screen.getByTestId("font-smaller")).toBeDisabled();
    await user.keyboard("++++++++");
    expect(panel).toHaveAttribute("data-font", "24");
    expect(screen.getByTestId("font-larger")).toBeDisabled();
    expect(window.localStorage.getItem(FONT_KEY)).toBe("24");
  });

  test("a saved text size is used; a value outside the list is ignored", async () => {
    serve();
    window.localStorage.setItem(FONT_KEY, "22");
    const first = await mount();
    expect(first.panel).toHaveAttribute("data-font", "22");
    first.panel.ownerDocument.body.innerHTML = "";
    window.localStorage.setItem(FONT_KEY, "999");
    const second = await mount();
    expect(second.panel).toHaveAttribute("data-font", "16");
  });

  test("T and the button switch between light and dark and remember the choice", async () => {
    serve();
    const { user } = await mount();
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("light"));
    expect(screen.getByTestId("panel-theme")).toHaveTextContent("Dark theme");
    await user.keyboard("t");
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
    expect(screen.getByTestId("panel-theme")).toHaveTextContent("Light theme");
    expect(window.localStorage.getItem("cp-theme")).toBe("dark");
    await user.click(screen.getByTestId("panel-theme"));
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("light"));
    expect(window.localStorage.getItem("cp-theme")).toBe("light");
  });

  test("? lists every shortcut; single keys can be switched off; / goes to the question box", async () => {
    serve();
    const { user, panel } = await mount();
    await user.keyboard("?");
    const list = await screen.findByTestId("shortcut-list");
    expect(within(list).getAllByRole("row")).toHaveLength(SHORTCUTS.length);
    for (const k of SHORTCUTS) expect(list).toHaveTextContent(k.does);
    expect(screen.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeInTheDocument();

    await user.keyboard("t"); // the list is open: single keys do nothing
    expect(document.documentElement.dataset.theme).toBe("light");
    await user.click(screen.getByTestId("shortcuts-toggle"));
    expect(window.localStorage.getItem(SHORTCUTS_KEY)).toBe("off");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("shortcut-list")).not.toBeInTheDocument());
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    await user.keyboard("t+/");
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(panel).toHaveAttribute("data-font", "16");
    expect(screen.getByTestId("panel-question")).not.toHaveFocus();

    await user.click(screen.getByTestId("panel-shortcuts"));
    await user.click(await screen.findByTestId("shortcuts-toggle"));
    expect(window.localStorage.getItem(SHORTCUTS_KEY)).toBe("on");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("shortcut-list")).not.toBeInTheDocument());
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    await user.keyboard("/");
    expect(screen.getByTestId("panel-question")).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.getByTestId("panel-question")).not.toHaveFocus();
  });

  test("an action sent by the host window (a global shortcut of the desktop companion) runs even with single keys off", async () => {
    const s = serve();
    window.localStorage.setItem(SHORTCUTS_KEY, "off");
    const { user, panel } = await mount();
    await ask(user, Q1, 1, s);
    const send = (detail: unknown) => act(() => void window.dispatchEvent(new CustomEvent(PANEL_ACTION_EVENT, { detail })));

    await user.keyboard("r"); // single keys are off
    expect(s.asked()).toHaveLength(1);

    send("regenerate");
    await screen.findByText("regenerate answer 2 in en");
    send("larger");
    expect(panel).toHaveAttribute("data-font", "18");
    send("smaller");
    expect(panel).toHaveAttribute("data-font", "16");
    send("theme");
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
    send("focus");
    expect(screen.getByTestId("panel-question")).toHaveFocus();
    send("pause");
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "paused"));
    send("pause");
    await waitFor(() => expect(panel).toHaveAttribute("data-status", "active"));
    send("clear");
    await waitFor(() => expect(screen.getByTestId("panel-empty")).toBeInTheDocument());

    for (const bad of ["delete-everything", "", 7, null, { action: "stop" }]) send(bad);
    expect(panel).toHaveAttribute("data-status", "active");
    expect(s.states()).toEqual(["pause", "resume", "clear"]);
  });
});
