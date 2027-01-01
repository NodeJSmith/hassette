import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Link } from "wouter";

import { Button } from "@/components/ui/button";

import { type Account, changePassword, getAccount, signOut } from "../api/endpoints";
import { Headline } from "../components/new-look/headline";
import { NewLookPage, PageTitle, PILL_CLASS, SectionHeading } from "../components/new-look/new-look-page";
import { Panel } from "../components/new-look/panel";
import { TEXT_LINK_CLASS } from "../components/new-look/text-link";
import { ErrorAlert } from "../components/shared/error-alert";
import { FormField } from "../components/shared/form-field";
import { EMPTY_NEW_PASSWORD, NewPasswordFields, newPasswordProblem } from "../components/shared/new-password-fields";
import { Spinner } from "../components/shared/spinner";
import { useAsyncAction } from "../hooks/use-async-action";
import { useDocumentTitle } from "../hooks/use-document-title";
import { useFormSubmit } from "../hooks/use-form-submit";
import { resolveAppUrl } from "../lib/base-path";
import { queryKeys } from "../lib/query-keys";
import { LOGIN_PATH, SETUP_PATH } from "../utils/app-routes";
import { AccountTokens } from "./account-tokens";

export function AccountPage() {
  useDocumentTitle("Account");
  const { data: account, isPending, error } = useQuery({ queryKey: queryKeys.account(), queryFn: getAccount });

  return (
    <NewLookPage testId="account-page">
      <PageTitle title="Account">{account?.signed_in && <LogOutButton />}</PageTitle>
      {isPending && <Spinner />}
      {error && (
        <div className="mt-4">
          <ErrorAlert>{error.message}</ErrorAlert>
        </div>
      )}
      {account && (
        <>
          <AccountHeadline account={account} />
          {account.username !== null && (
            <>
              <SectionHeading>Password</SectionHeading>
              <PasswordForm currentRequired={account.current_password_required} />
            </>
          )}
          <SectionHeading>API tokens</SectionHeading>
          <AccountTokens />
        </>
      )}
    </NewLookPage>
  );
}

function AccountHeadline({ account }: { account: Account }) {
  if (account.signed_in) return <Headline tone="neutral" title={`Logged in as ${account.username}`} />;
  if (account.username === null) {
    return (
      <Headline
        tone="neutral"
        title="No account"
        detail={
          <>
            This address needs no login.{" "}
            <Link href={SETUP_PATH} className={TEXT_LINK_CLASS}>
              Create an account
            </Link>{" "}
            to log in from anywhere else.
          </>
        }
      />
    );
  }
  return (
    <Headline
      tone="neutral"
      title="No login needed here"
      detail={`From anywhere else, log in as ${account.username}.`}
    />
  );
}

function LogOutButton() {
  const { loading, run } = useAsyncAction();
  const logOut = async () => {
    try {
      await signOut();
      // A full load, so nothing fetched while logged in stays in memory.
      window.location.assign(resolveAppUrl(LOGIN_PATH));
    } catch (err) {
      toast.error("Couldn't log out", { description: err instanceof Error ? err.message : undefined });
    }
  };
  return (
    <Button
      variant="outline"
      className={PILL_CLASS}
      disabled={loading}
      onClick={() => void run(logOut)}
      data-testid="btn-log-out"
    >
      {loading ? "Logging out…" : "Log out"}
    </Button>
  );
}

function PasswordForm({ currentRequired }: { currentRequired: boolean }) {
  const [current, setCurrent] = useState("");
  const [newPassword, setNewPassword] = useState(EMPTY_NEW_PASSWORD);
  const { submitting, error, submit } = useFormSubmit();

  const change = async () => {
    await changePassword({
      new_password: newPassword.password,
      current_password: currentRequired ? current : null,
    });
    setCurrent("");
    setNewPassword(EMPTY_NEW_PASSWORD);
    toast.success("Password changed", { description: "Every other browser is logged out." });
  };

  return (
    <Panel>
      <form
        className="flex max-w-sm flex-col gap-4 px-2 py-4"
        onSubmit={(event) => void submit(event, change, newPasswordProblem(newPassword))}
        data-testid="password-form"
      >
        {currentRequired && (
          <FormField
            label="Current password"
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={setCurrent}
            data-testid="current-password-input"
          />
        )}
        <NewPasswordFields label="New password" value={newPassword} onChange={setNewPassword} />
        {error && <ErrorAlert data-testid="password-error">{error}</ErrorAlert>}
        <div>
          <Button type="submit" disabled={submitting}>
            {submitting ? "Changing…" : "Change password"}
          </Button>
        </div>
      </form>
    </Panel>
  );
}
