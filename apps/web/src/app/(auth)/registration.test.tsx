import { render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { Providers } from "@/components/providers";
import { api } from "@/lib/api/client";
import { fakeFetch, json, labelAsMock, problem } from "@/test/server";
import LoginPage from "./login/page";
import RegisterPage from "./register/page";

labelAsMock();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push: vi.fn() }), usePathname: () => "/login" }));

function serve(open: boolean | null) {
  const f = fakeFetch((c) => {
    if (c.path === "/api/auth/registration") return open === null ? problem(503, "unavailable", "down") : json({ open });
    if (c.path === "/api/auth/sso/providers") return json([]);
    return problem(404, "not_found", `no fake for ${c.method} ${c.path}`);
  });
  api.setToken(null);
  api.configure({ fetch: f.fetch });
  return f;
}

test("sign-in offers an account only where one can be created", async () => {
  serve(true);
  render(<Providers><LoginPage /></Providers>);
  expect(await screen.findByRole("link", { name: "Create an account" })).toBeTruthy();
});

test.each([false, null])("sign-in offers no account when registration is %s", async (open) => {
  const f = serve(open);
  render(<Providers><LoginPage /></Providers>);
  await waitFor(() => expect(f.of("GET", "/api/auth/registration").length).toBe(1));
  await new Promise((r) => setTimeout(r, 30));
  expect(screen.queryByRole("link", { name: "Create an account" })).toBeNull();
  expect(screen.getByTestId("login-submit")).toBeTruthy();
});

test("the registration page explains a closed installation instead of showing a form", async () => {
  serve(false);
  render(<Providers><RegisterPage /></Providers>);
  expect(await screen.findByRole("heading", { name: "Registration is closed" })).toBeTruthy();
  expect(screen.queryByTestId("register-submit")).toBeNull();
});
