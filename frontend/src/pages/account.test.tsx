import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Account, ApiToken } from "../api/endpoints";
import { recordRequests, rejectRequests, renderAt, withAccount } from "../test/auth-page-helpers";
import { ACCOUNT_PATH, SETUP_PATH } from "../utils/app-routes";
import { AccountPage } from "./account";

const SIGNED_IN: Account = { username: "jess", signed_in: true, current_password_required: true };
const BEHIND_PROXY: Account = { username: "jess", signed_in: false, current_password_required: false };

function token(overrides: Partial<ApiToken> = {}): ApiToken {
  return {
    id: 7,
    name: "backup script",
    created_at: Date.now() / 1000,
    last_used_at: null,
    replaceable: false,
    ...overrides,
  };
}

describe("AccountPage", () => {
  it("names who is logged in, and offers to log out", async () => {
    withAccount(SIGNED_IN);
    renderAt(ACCOUNT_PATH, <AccountPage />);

    expect((await screen.findByRole("heading", { level: 1 })).textContent).toBe("Logged in as jess");
    expect(screen.getByTestId("btn-log-out")).toBeDefined();
  });

  it("offers to create an account, with no password form, when there is none", async () => {
    withAccount({ username: null, signed_in: false, current_password_required: false });
    renderAt(ACCOUNT_PATH, <AccountPage />);

    const link = await screen.findByRole("link", { name: "Create an account" });
    expect(link.getAttribute("href")).toBe(SETUP_PATH);
    expect(screen.queryByTestId("password-form")).toBeNull();
    expect(screen.queryByTestId("btn-log-out")).toBeNull();
  });

  it("changes the password with the current one", async () => {
    withAccount(SIGNED_IN);
    const received = recordRequests("put", "/api/auth/account/password");
    renderAt(ACCOUNT_PATH, <AccountPage />);
    const user = userEvent.setup();

    await user.type(await screen.findByTestId("current-password-input"), "old password");
    await user.type(screen.getByTestId("new-password-input"), "new password");
    await user.type(screen.getByTestId("new-password-again-input"), "new password");
    await user.click(screen.getByRole("button", { name: "Change password" }));

    await waitFor(() => expect(received).toEqual([{ current_password: "old password", new_password: "new password" }]));
    await waitFor(() => expect(screen.getByTestId<HTMLInputElement>("current-password-input").value).toBe(""));
  });

  it("doesn't ask a trusted proxy's visitor for the current password", async () => {
    withAccount(BEHIND_PROXY);
    renderAt(ACCOUNT_PATH, <AccountPage />);

    await screen.findByTestId("password-form");
    expect(screen.queryByTestId("current-password-input")).toBeNull();
  });

  it("shows a new token once it's created", async () => {
    withAccount(SIGNED_IN);
    const received = recordRequests("post", "/api/auth/tokens", { token: "hassette_abc", info: token() });
    renderAt(ACCOUNT_PATH, <AccountPage />);
    const user = userEvent.setup();

    await user.type(await screen.findByTestId("token-name-input"), "backup script");
    await user.click(screen.getByRole("button", { name: "Create token" }));

    expect((await screen.findByTestId("new-token")).textContent).toContain("hassette_abc");
    expect(received).toEqual([{ name: "backup script" }]);
  });

  it("revokes a token after a confirmation", async () => {
    withAccount(SIGNED_IN, [token()]);
    const revoked = recordRequests("delete", "/api/auth/tokens/7");
    renderAt(ACCOUNT_PATH, <AccountPage />);
    const user = userEvent.setup();

    const row = await screen.findByTestId("api-token");
    expect(row.textContent).toContain("Created today, never used");
    await user.click(within(row).getByRole("button", { name: "Revoke backup script" }));
    expect(revoked).toEqual([]);
    await user.click(screen.getByTestId("confirm-end-token"));

    await waitFor(() => expect(revoked).toHaveLength(1));
  });

  it("replaces the add-on's token instead of revoking it", async () => {
    withAccount(BEHIND_PROXY, [token({ name: "Home Assistant add-on", replaceable: true })]);
    const replaced = recordRequests("post", "/api/auth/addon-token/replace");
    renderAt(ACCOUNT_PATH, <AccountPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Replace Home Assistant add-on" }));
    await user.click(screen.getByTestId("confirm-end-token"));

    await waitFor(() => expect(replaced).toHaveLength(1));
  });

  it("shows a wrong current password in the form", async () => {
    withAccount(SIGNED_IN);
    rejectRequests("put", "/api/auth/account/password", 401, "invalid_credentials", "The current password is wrong");
    renderAt(ACCOUNT_PATH, <AccountPage />);
    const user = userEvent.setup();

    await user.type(await screen.findByTestId("current-password-input"), "wrong");
    await user.type(screen.getByTestId("new-password-input"), "new password");
    await user.type(screen.getByTestId("new-password-again-input"), "new password");
    await user.click(screen.getByRole("button", { name: "Change password" }));

    expect((await screen.findByTestId("password-error")).textContent).toBe("The current password is wrong");
  });
});
