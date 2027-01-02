import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { recordRequests, rejectRequests, renderAt, withAuthStatus } from "../test/auth-page-helpers";
import { ACCOUNT_PATH, HOME_PATH, LOGIN_PATH, SETUP_PATH } from "../utils/app-routes";
import { SetupPage } from "./setup";

const SETUP_ROUTE = "/api/auth/setup";

async function fillAndCreate({ code, again = "correct horse" }: { code?: string; again?: string }) {
  const user = userEvent.setup();
  await user.type(await screen.findByTestId("setup-username-input"), "jess");
  if (code !== undefined) await user.type(screen.getByTestId("setup-code-input"), code);
  await user.type(screen.getByTestId("new-password-input"), "correct horse");
  await user.type(screen.getByTestId("new-password-again-input"), again);
  await user.click(screen.getByRole("button", { name: "Create account" }));
}

describe("SetupPage", () => {
  it("creates the account with the setup code, then goes home", async () => {
    withAuthStatus({ account_exists: false, setup_code_required: true });
    const received = recordRequests("post", SETUP_ROUTE);
    const { history } = renderAt(SETUP_PATH, <SetupPage />);

    await fillAndCreate({ code: "from-the-log" });

    await waitFor(() => expect(history[history.length - 1]).toBe(HOME_PATH));
    expect(received).toEqual([{ username: "jess", password: "correct horse", setup_code: "from-the-log" }]);
  });

  it("asks for no code through a trusted proxy, and goes back to Account", async () => {
    withAuthStatus({ account_exists: false, setup_code_required: false });
    const received = recordRequests("post", SETUP_ROUTE);
    const { history } = renderAt(SETUP_PATH, <SetupPage />);

    await screen.findByTestId("setup-username-input");
    expect(screen.queryByTestId("setup-code-input")).toBeNull();
    await fillAndCreate({});

    await waitFor(() => expect(history[history.length - 1]).toBe(ACCOUNT_PATH));
    expect(received).toEqual([{ username: "jess", password: "correct horse", setup_code: null }]);
  });

  it("sends nothing when the two passwords differ", async () => {
    withAuthStatus({ account_exists: false, setup_code_required: false });
    const received = recordRequests("post", SETUP_ROUTE);
    renderAt(SETUP_PATH, <SetupPage />);

    await fillAndCreate({ again: "something else" });

    expect((await screen.findByTestId("setup-error")).textContent).toBe("The two passwords don't match.");
    expect(received).toEqual([]);
  });

  it("shows a wrong setup code in the form", async () => {
    withAuthStatus({ account_exists: false, setup_code_required: true });
    rejectRequests("post", SETUP_ROUTE, 401, "invalid_setup_code", "That isn't the setup code");
    renderAt(SETUP_PATH, <SetupPage />);

    await fillAndCreate({ code: "guess" });

    expect((await screen.findByTestId("setup-error")).textContent).toBe("That isn't the setup code");
  });

  it("goes to login when the account exists", async () => {
    withAuthStatus({ account_exists: true, setup_code_required: false });
    const { history } = renderAt(SETUP_PATH, <SetupPage />);

    await waitFor(() => expect(history[history.length - 1]).toBe(LOGIN_PATH));
  });
});
