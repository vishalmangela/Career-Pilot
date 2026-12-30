import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { Providers } from "@/components/providers";
import { fakeFetch, json, labelAsMock } from "@/test/server";
import { SuggestWording } from "./suggest";

labelAsMock();

const LINES = [{ text: "First line.", fact_ids: ["f1"] }, { text: "Second line.", fact_ids: ["f2"] }];

function show(answer: unknown) {
  const f = fakeFetch(() => json(answer));
  vi.stubGlobal("fetch", f.fetch);
  const apply = vi.fn();
  render(
    <Providers>
      <SuggestWording kind="resume" lines={LINES} apply={apply} />
    </Providers>,
  );
  return apply;
}

test("a suggestion changes the draft only when the person uses it", async () => {
  const apply = show({ suggestions: [null, "A better second line."], reason: null });
  await userEvent.click(screen.getByTestId("suggest-wording"));
  expect(await screen.findByText(/A better second line/)).toBeTruthy();
  expect(screen.getByText(/Now: Second line/)).toBeTruthy();
  expect(apply).not.toHaveBeenCalled();
  await userEvent.click(screen.getByText("Use this"));
  expect(apply.mock.calls).toEqual([[1, "A better second line."]]);
  expect(screen.queryByText("Use this")).toBeNull();
});

test("says what to do when no AI service may be used", async () => {
  show({ suggestions: [null, null], reason: "no_permitted_provider" });
  await userEvent.click(screen.getByTestId("suggest-wording"));
  expect(await screen.findByText(/Connect one under Providers/)).toBeTruthy();
});
