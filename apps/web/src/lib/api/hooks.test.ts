import { describe, expect, test } from "vitest";
import { ApiError } from "./client";
import { describeError, keyFor, problemText } from "./hooks";

describe("describeError: what a person is told when a request fails", () => {
  test("field errors are listed with their field", () => {
    const e = new ApiError(422, "validation_failed", "Check the highlighted fields.", "cid-1", [{ field: "email", message: "is not an address" }, { message: "password is too short" }, {}]);
    expect(describeError(e)).toEqual({ title: "Check the highlighted fields.", detail: "email: is not an address; password is too short", reference: "cid-1" });
    expect(problemText(e)).toBe("Check the highlighted fields. email: is not an address; password is too short");
  });

  test("an object detail shows its plain values and leaves nested data out", () => {
    const e = new ApiError(409, "cap_reached", "The daily limit is reached.", undefined, { limit: 5, resets_at: "tomorrow", allowed_values: ["a", "b"], nested: { secret: "x" }, mixed: ["a", 1] });
    expect(describeError(e)).toEqual({ title: "The daily limit is reached.", detail: "limit: 5; resets at: tomorrow; allowed values: a, b", reference: undefined });
  });

  test("no detail means only the message", () => {
    const e = new ApiError(404, "not_found", "That application does not exist.", "cid-2");
    expect(describeError(e)).toEqual({ title: "That application does not exist.", detail: undefined, reference: "cid-2" });
    expect(problemText(e)).toBe("That application does not exist.");
    expect(describeError(new ApiError(400, "bad", "Bad.", undefined, {})).detail).toBeUndefined();
  });

  test("other errors keep their message; anything else gets a neutral sentence", () => {
    expect(describeError(new Error("The file is too large."))).toEqual({ title: "The file is too large." });
    expect(describeError("boom")).toEqual({ title: "Something went wrong." });
    expect(problemText(undefined)).toBe("Something went wrong.");
  });
});

describe("keyFor: the cache key of a request", () => {
  test("depends on the path template, the path values and the query", () => {
    expect(keyFor("/applications")).toEqual(["/applications", null, null]);
    const a = keyFor("/applications/{application_id}/workspace", { path: { application_id: "a1" }, query: { view: "presentation" } });
    const b = keyFor("/applications/{application_id}/workspace", { path: { application_id: "a1" } });
    expect(a).toEqual(["/applications/{application_id}/workspace", { application_id: "a1" }, { view: "presentation" }]);
    expect(a).not.toEqual(b);
  });
});
