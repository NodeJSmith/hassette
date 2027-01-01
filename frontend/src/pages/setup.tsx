import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Redirect, useLocation } from "wouter";

import { ErrorAlert } from "@/components/shared/error-alert";
import { FormField, USERNAME_INPUT } from "@/components/shared/form-field";
import { EMPTY_NEW_PASSWORD, NewPasswordFields, newPasswordProblem } from "@/components/shared/new-password-fields";
import { Button } from "@/components/ui/button";

import { type AuthStatus, createAccount } from "../api/endpoints";
import { useDocumentTitle } from "../hooks/use-document-title";
import { useFormSubmit } from "../hooks/use-form-submit";
import { queryKeys } from "../lib/query-keys";
import { ACCOUNT_PATH, HOME_PATH, LOGIN_PATH } from "../utils/app-routes";
import { SignedOutPage } from "./signed-out-page";

/** Creates the server's account. Someone already in through a proxy gets here from the Account page, and goes back. */
export function SetupPage() {
  useDocumentTitle("Create account");
  const [, navigate] = useLocation();
  const queryClient = useQueryClient();
  const [setupCode, setSetupCode] = useState("");
  const [username, setUsername] = useState("");
  const [newPassword, setNewPassword] = useState(EMPTY_NEW_PASSWORD);
  const { submitting, error, submit } = useFormSubmit();

  const create = async ({ setup_code_required: codeRequired }: AuthStatus) => {
    await createAccount({ username, password: newPassword.password, setup_code: codeRequired ? setupCode : null });
    await queryClient.invalidateQueries({ queryKey: queryKeys.account() });
    // Someone who needs no code was already using the UI, and came from the Account page.
    navigate(codeRequired ? HOME_PATH : ACCOUNT_PATH);
  };

  return (
    <SignedOutPage
      title="Create account"
      testId="setup-page"
      onSubmit={(event, status) => void submit(event, () => create(status), newPasswordProblem(newPassword))}
    >
      {(status) =>
        status.account_exists ? (
          <Redirect to={LOGIN_PATH} replace />
        ) : (
          <>
            {status.setup_code_required && (
              <FormField
                label="Setup code"
                hint="Printed in Hassette's log when it started"
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                value={setupCode}
                onChange={setSetupCode}
                data-testid="setup-code-input"
              />
            )}
            <FormField
              {...USERNAME_INPUT}
              label="Username"
              value={username}
              onChange={setUsername}
              data-testid="setup-username-input"
            />
            <NewPasswordFields label="Password" value={newPassword} onChange={setNewPassword} />
            {error && <ErrorAlert data-testid="setup-error">{error}</ErrorAlert>}
            <Button type="submit" disabled={submitting}>
              {submitting ? "Creating account…" : "Create account"}
            </Button>
          </>
        )
      }
    </SignedOutPage>
  );
}
