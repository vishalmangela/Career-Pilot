import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import { Providers } from "@/components/providers";
import { api } from "@/lib/api/client";
import { fakeFetch, json, labelAsMock, problem, type Handler } from "@/test/server";
import { PresentationView } from "./presentation";

labelAsMock();

const WARNING = "Anything in a shared window or screen is visible to other participants. This view is not hidden from screen sharing.";
const PROJECTION = {
  application_id: "a1",
  workspace_id: "w1",
  job: { id: "j1", title: "Cloud Operations Head", employer: "Harbourline Technologies Pvt Ltd", location: "Mumbai, India (Hybrid)", seniority: "head" },
  documents: { state: "submitted", label: "Submitted documents (pinned)" },
  interviews: [{ id: "i1", round_name: "Technical round", round_type: "technical", scheduled_at: "2026-12-27T17:58:21+00:00", duration_min: 60, status: "scheduled" }],
  view: "presentation",
  screen_share_warning: WARNING,
};

function serve(handler: Handler) {
  const f = fakeFetch(handler);
  api.setToken(null);
  api.configure({ fetch: f.fetch });
  return f;
}

beforeEach(() => {
  window.localStorage.clear();
});

describe("PresentationView", () => {
  test("asks the API for the presentation projection only, and shows the role and the screen-share warning", async () => {
    const f = serve(() => json(PROJECTION));
    render(
      <Providers>
        <PresentationView applicationId="a1" />
      </Providers>,
    );
    expect(screen.getByTestId("loading-state")).toBeInTheDocument();
    const view = await screen.findByTestId("presentation-view");
    expect(view).toHaveAttribute("data-view", "presentation");
    expect(screen.getByTestId("screen-share-warning")).toHaveTextContent(WARNING);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Cloud Operations Head");
    expect(view).toHaveTextContent("Harbourline Technologies Pvt Ltd, Mumbai, India (Hybrid)");
    expect(screen.getByRole("list", { name: "Interview rounds" })).toHaveTextContent("Technical round (technical)");
    expect(view).toHaveTextContent("60 minutes");
    expect(view).toHaveTextContent("Open this view from a session to show its current question and answer here.");
    expect(screen.queryByTestId("interview-panel")).not.toBeInTheDocument();

    expect(f.calls.map((c) => `${c.method} ${c.path}${c.search}`)).toEqual(["GET /api/applications/a1/workspace?view=presentation"]);
  });

  test("renders only the fields of the projection: anything else in the answer stays off the screen", async () => {
    // The server builds the projection from an allow-list. This checks the second line of defence: the
    // component has no generic rendering that would show a field it was not written for.
    serve(() => json({ ...PROJECTION, private_notes: "PRIVATE-NOTE-UNIT", research: { summary: "RESEARCH-UNIT" }, job: { ...PROJECTION.job, recruiter_email: "recruiter-unit@example.test" }, interviews: [{ ...PROJECTION.interviews[0], meeting_url: "https://meet.example.test/unit", interviewers: ["INTERVIEWER-UNIT"] }] }));
    const { container } = render(
      <Providers>
        <PresentationView applicationId="a1" />
      </Providers>,
    );
    await screen.findByTestId("presentation-view");
    for (const hidden of ["PRIVATE-NOTE-UNIT", "RESEARCH-UNIT", "recruiter-unit@example.test", "meet.example.test", "INTERVIEWER-UNIT"]) expect(container.innerHTML).not.toContain(hidden);
  });

  test("the in-page preview is the same view without the hint to open a session", async () => {
    serve(() => json({ ...PROJECTION, interviews: [] }));
    render(
      <Providers>
        <PresentationView applicationId="a1" preview />
      </Providers>,
    );
    const view = await screen.findByTestId("presentation-view");
    expect(view).toHaveTextContent("No interview round is recorded.");
    expect(view).not.toHaveTextContent("Open this view from a session");
    expect(screen.getByTestId("screen-share-warning")).toHaveTextContent("not hidden from screen sharing");
  });

  test("a refused request shows the reason and a way to try again; nothing of the workspace is shown", async () => {
    let allowed = false;
    const f = serve(() => (allowed ? json(PROJECTION) : problem(404, "not_found", "That application does not exist.", { correlation_id: "cid-77" })));
    render(
      <Providers>
        <PresentationView applicationId="missing" />
      </Providers>,
    );
    const error = await screen.findByTestId("error-state");
    expect(error).toHaveTextContent("The presentation view could not be loaded.");
    expect(error).toHaveTextContent("That application does not exist.");
    expect(error).toHaveTextContent("Reference cid-77");
    expect(screen.queryByTestId("presentation-view")).not.toBeInTheDocument();
    expect(f.calls).toHaveLength(1); // a refusal (4xx) is not retried on its own

    allowed = true;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByTestId("presentation-view")).toBeInTheDocument());
  });
});
