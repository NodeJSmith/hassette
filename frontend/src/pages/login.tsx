import { useState } from "react";
import { Redirect, useLocation } from "wouter";

import { ErrorAlert } from "@/components/shared/error-alert";
import { FormField, USERNAME_INPUT } from "@/components/shared/form-field";
import { Button } from "@/components/ui/button";

import { signIn } from "../api/endpoints";
import { useDocumentTitle } from "../hooks/use-document-title";
import { useFormSubmit } from "../hooks/use-form-submit";
import { HOME_PATH, SETUP_PATH } from "../utils/app-routes";
import { SignedOutPage } from "./signed-out-page";

export function LoginPage() {
  useDocumentTitle("Log in");
  const [, navigate] = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const { submitting, error, submit } = useFormSubmit();

  const logIn = async () => {
    await signIn({ username, password });
    navigate(HOME_PATH);
  };

  return (
    <SignedOutPage title="Log in" testId="login-page" onSubmit={(event) => void submit(event, logIn)}>
      {(status) =>
        status.account_exists ? (
          <>
            <FormField
              {...USERNAME_INPUT}
              label="Username"
              value={username}
              onChange={setUsername}
              data-testid="login-username-input"
            />
            <FormField
              label="Password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={setPassword}
              data-testid="login-password-input"
            />
            {error && <ErrorAlert data-testid="login-error">{error}</ErrorAlert>}
            <Button type="submit" disabled={submitting}>
              {submitting ? "Logging in…" : "Log in"}
            </Button>
          </>
        ) : (
          <Redirect to={SETUP_PATH} replace />
        )
      }
    </SignedOutPage>
  );
}
