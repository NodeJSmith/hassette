import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { recordRequests, rejectRequests, renderAt, withAuthStatus } from "../test/auth-page-helpers";
import { server } from "../test/server";
import { HOME_PATH, LOGIN_PATH, SETUP_PATH } from "../utils/app-routes";
import { LoginPage } from "./login";

const SESSION_PATH = "/api/auth/session";

async function logIn(password = "correct horse") {
  const user = userEvent.setup();
  await user.type(await screen.findByTestId("login-username-input"), "jess");
  await user.type(screen.getByTestId("login-password-input"), password);
  await user.click(screen.getByRole("button", { name: "Log in" }));
}

describe("LoginPage", () => {
  beforeEach(() => withAuthStatus({ account_exists: true, setup_code_required: false }));

  it("sends the username and password, then goes home", async () => {
    const received = recordRequests("post", SESSION_PATH);
    const { history } = renderAt(LOGIN_PATH, <LoginPage />);

    await logIn();

    await waitFor(() => expect(history[history.length - 1]).toBe(HOME_PATH));
    expect(received).toEqual([{ username: "jess", password: "correct horse" }]);
  });

  it.each([
    [401, "invalid_credentials", "Wrong username or password"],
    [429, "sign_in_paused", "Too many wrong passwords. Try again in 5 minutes."],
  ])("shows a %s in the form and stays", async (status, code, detail) => {
    rejectRequests("post", SESSION_PATH, status, code, detail);
    const { history } = renderAt(LOGIN_PATH, <LoginPage />);

    await logIn("wrong");

    expect((await screen.findByTestId("login-error")).textContent).toBe(detail);
    expect(history).toEqual([LOGIN_PATH]);
    expect(screen.getByRole("button", { name: "Log in" }).hasAttribute("disabled")).toBe(false);
  });

  it("says so when nothing answers", async () => {
    server.use(http.post(SESSION_PATH, () => HttpResponse.error()));
    renderAt(LOGIN_PATH, <LoginPage />);

    await logIn();

    expect((await screen.findByTestId("login-error")).textContent).toMatch(/Could not reach the server/);
  });

  it("goes to setup when the server has no account", async () => {
    withAuthStatus({ account_exists: false, setup_code_required: true });
    const { history } = renderAt(LOGIN_PATH, <LoginPage />);

    await waitFor(() => expect(history[history.length - 1]).toBe(SETUP_PATH));
  });

  it("says to check the log when the account database can't be read", async () => {
    server.use(
      http.get("/api/auth/status", () =>
        HttpResponse.json({ code: "auth_store_unavailable", detail: "Its log names the file" }, { status: 503 }),
      ),
    );
    renderAt(LOGIN_PATH, <LoginPage />);

    expect((await screen.findByTestId("auth-status-error")).textContent).toBe("Its log names the file");
    expect(screen.queryByTestId("login-username-input")).toBeNull();
  });
});
