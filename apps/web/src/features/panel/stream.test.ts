import { describe, expect, test } from "vitest";
import { admit, applyEvent, createGate, emptyAnswer, emptyTurn, providerText, SOURCE_TEXT, type Turn } from "./stream";

const tag = (generation: number, turn_no: number, extra: Record<string, unknown> = {}) => ({ session_id: "s1", application_id: "a1", generation, turn_no, ...extra });

describe("the gate: only the stream of the question on screen is shown", () => {
  test("locks on to the first event and admits the rest of that stream", () => {
    const gate = createGate("s1", "a1");
    expect(admit(gate, tag(4, 2, { type: "talking_point" }))).toBe(true);
    expect(gate).toMatchObject({ generation: 4, turnNo: 2, dropped: 0 });
    expect(admit(gate, tag(4, 2, { type: "summary" }))).toBe(true);
    expect(admit(gate, tag(4, 2, { type: "end" }))).toBe(true);
    expect(gate.dropped).toBe(0);
  });

  test("drops a late event of an earlier or later stream, or of another turn", () => {
    const gate = createGate("s1", "a1");
    admit(gate, tag(4, 2));
    expect(admit(gate, tag(3, 2, { type: "summary", text: "old answer" }))).toBe(false);
    expect(admit(gate, tag(5, 2))).toBe(false);
    expect(admit(gate, tag(4, 1))).toBe(false);
    expect(gate.dropped).toBe(3);
    expect(gate).toMatchObject({ generation: 4, turnNo: 2 });
  });

  test("drops events of another session or another application, even as the first event", () => {
    const gate = createGate("s1", "a1");
    expect(admit(gate, { ...tag(1, 1), session_id: "s2" })).toBe(false);
    expect(admit(gate, { ...tag(1, 1), application_id: "a2" })).toBe(false);
    expect(gate.generation).toBeNull();
    expect(admit(gate, tag(1, 1))).toBe(true);
  });

  test("drops events that do not say which stream they belong to", () => {
    const gate = createGate("s1", "a1");
    expect(admit(gate, { session_id: "s1", application_id: "a1", type: "summary", text: "untagged" })).toBe(false);
    expect(admit(gate, { session_id: "s1", application_id: "a1", generation: "4", turn_no: 2 })).toBe(false);
    expect(gate.dropped).toBe(2);
  });

  test("a closed gate (pause, stop, clear, a newer question) admits nothing", () => {
    const gate = createGate("s1", "a1");
    admit(gate, tag(4, 2));
    gate.closed = true;
    expect(admit(gate, tag(4, 2, { type: "summary" }))).toBe(false);
    expect(gate.dropped).toBe(1);
  });
});

describe("folding events into the turn", () => {
  const start = (): Turn => emptyTurn("How did you cut cloud spend?");

  test("a new turn is waiting and empty", () => {
    expect(start()).toEqual({ asked: "How did you cut cloud spend?", generation: null, turnNo: null, answers: [], state: "waiting", latency: null, targets: null, misses: [], error: null });
  });

  test("talking points first, then the short answer, then detail", () => {
    let t = start();
    t = applyEvent(t, tag(1, 1, { type: "talking_point", text: "Visibility first", question: "How did you cut cloud spend?" }));
    expect(t.state).toBe("streaming");
    expect(t).toMatchObject({ generation: 1, turnNo: 1 });
    t = applyEvent(t, tag(1, 1, { type: "talking_point", text: "Then rightsizing" }));
    t = applyEvent(t, tag(1, 1, { type: "summary", text: "I started with allocation.", format: "star", labels: ["From your verified case library", 7], word_count: 4 }));
    t = applyEvent(t, tag(1, 1, { type: "expanded", text: "Part one." }));
    t = applyEvent(t, tag(1, 1, { type: "expanded", text: "Part two." }));
    expect(t.answers).toHaveLength(1);
    expect(t.answers[0]).toMatchObject({
      index: 0, question: "How did you cut cloud spend?", points: ["Visibility first", "Then rightsizing"], summary: "I started with allocation.", format: "star",
      labels: ["From your verified case library"], wordCount: 4, expanded: ["Part one.", "Part two."], done: false,
    });
  });

  test("case, follow-ups and the closing facts of an answer", () => {
    let t = start();
    t = applyEvent(t, tag(1, 1, { type: "case", case: { id: "c1", title: "FinOps programme", kind: "verified" } }));
    t = applyEvent(t, tag(1, 1, { type: "follow_ups", items: ["How do you forecast?", 3, null, "Who owned the budget?"] }));
    t = applyEvent(t, tag(1, 1, { type: "diagram", text: "A -> B" }));
    t = applyEvent(
      t,
      tag(1, 1, {
        type: "done", source: "verified_case", uncertainty: "Based on one case.", keywords: ["tagging", "showback"], references: [{ title: "FinOps Framework" }], evidence: [{ fact_id: "f1" }],
        within_limits: true, removed_claims: 2, needs_clarification: false, contradictions: [{ earlier: "x", now: "y" }], language_support: "framing_only", model: { used: false, reason: "model_not_enabled_for_capability" },
      }),
    );
    expect(t.answers[0]).toMatchObject({
      caseInfo: { id: "c1", title: "FinOps programme", kind: "verified" }, followUps: ["How do you forecast?", "Who owned the budget?"], diagram: "A -> B", done: true, source: "verified_case",
      uncertainty: "Based on one case.", keywords: ["tagging", "showback"], references: [{ title: "FinOps Framework" }], withinLimits: true, removedClaims: 2, needsClarification: false,
      contradictions: [{ earlier: "x", now: "y" }], languageSupport: "framing_only", model: { used: false, reason: "model_not_enabled_for_capability" },
    });
    expect(t.state).toBe("streaming");
  });

  test("the end event completes the turn and carries the measured latency", () => {
    let t = applyEvent(start(), tag(1, 1, { type: "summary", text: "Short." }));
    t = applyEvent(t, tag(1, 1, { type: "end", latency_ms: { first_token: 900, concise: 4800 }, targets_ms: { first_token: 2000, concise: 4000 }, misses: ["concise"] }));
    expect(t).toMatchObject({ state: "complete", latency: { first_token: 900, concise: 4800 }, targets: { first_token: 2000, concise: 4000 }, misses: ["concise"] });
    expect(t.answers[0].summary).toBe("Short.");
  });

  test("a cancelled stream keeps what was shown and is marked cancelled", () => {
    let t = applyEvent(start(), tag(1, 1, { type: "talking_point", text: "One" }));
    t = applyEvent(t, tag(1, 1, { type: "cancelled" }));
    expect(t.state).toBe("cancelled");
    expect(t.answers[0].points).toEqual(["One"]);
  });

  test("a question with two parts gets one answer per part", () => {
    let t = applyEvent(start(), tag(1, 1, { type: "summary", answer_index: 0, text: "First part.", question: "Part A?" }));
    t = applyEvent(t, tag(1, 1, { type: "summary", answer_index: 1, text: "Second part.", question: "Part B?" }));
    expect(t.answers.map((a) => [a.index, a.question, a.summary])).toEqual([[0, "Part A?", "First part."], [1, "Part B?", "Second part."]]);
  });

  test("malformed values do not reach the screen", () => {
    let t = applyEvent(start(), tag(1, 1, { type: "summary", text: 42, format: 7, labels: "x", word_count: "many" }));
    t = applyEvent(t, tag(1, 1, { type: "talking_point", text: { html: "<b>x</b>" } }));
    t = applyEvent(t, tag(1, 1, { type: "done", source: 5, keywords: "tagging", references: "x", removed_claims: "2", within_limits: "yes" }));
    t = applyEvent(t, tag(1, 1, { type: "something_new", text: "ignored" }));
    expect(t.answers[0]).toMatchObject({ summary: "", format: null, labels: [], wordCount: null, points: [], source: null, keywords: [], references: [], removedClaims: 0, withinLimits: null });
  });

  test("the previous turn object is never changed", () => {
    const before = applyEvent(start(), tag(1, 1, { type: "talking_point", text: "One" }));
    const snapshot = JSON.stringify(before);
    const after = applyEvent(before, tag(1, 1, { type: "talking_point", text: "Two" }));
    expect(JSON.stringify(before)).toBe(snapshot);
    expect(after).not.toBe(before);
    expect(after.answers[0]).not.toBe(before.answers[0]);
    expect(after.answers[0].points).toEqual(["One", "Two"]);
  });

  test("an empty answer has no content and is not done", () => {
    expect(emptyAnswer(2)).toMatchObject({ index: 2, summary: "", points: [], expanded: [], followUps: [], keywords: [], model: null, done: false, caseInfo: null });
  });
});

describe("who produced the answer, in plain words", () => {
  test.each([
    [null, "Not answered yet"],
    [{ used: true, provider: "sandbox-private" }, "Re-worded by sandbox-private"],
    [{ used: true }, "Re-worded by a model"],
    [{ used: false, reason: "model_not_enabled_for_capability" }, "Composed on the server from your material. No model call."],
    [{ used: false, reason: "deadline_exceeded" }, "Composed on the server. The model was too slow and was skipped."],
    [{ used: false, reason: "provider_timeout" }, "Composed on the server. The model was too slow and was skipped."],
    [{ used: false, reason: "rewrite_rejected" }, "Composed on the server from your material (rewrite rejected)"],
    [{ used: false }, "Composed on the server from your material"],
  ])("%j -> %s", (model, text) => {
    expect(providerText(model)).toBe(text);
  });

  test("every source the server can name has a sentence that says whose experience it is", () => {
    expect(Object.keys(SOURCE_TEXT).sort()).toEqual(["facts", "general_knowledge", "hypothetical", "none", "verified_case"]);
    expect(SOURCE_TEXT.hypothetical).toMatch(/not something you have done/);
    expect(SOURCE_TEXT.general_knowledge).toMatch(/not your own experience/);
  });
});
