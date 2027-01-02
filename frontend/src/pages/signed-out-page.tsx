import { useQuery } from "@tanstack/react-query";
import type { FormEvent, ReactNode } from "react";

import { ErrorAlert } from "@/components/shared/error-alert";
import { Spinner } from "@/components/shared/spinner";
import { cardVariants } from "@/components/ui/card";
import { cn } from "@/lib/utils";

import { formErrorMessage } from "../api/client";
import { type AuthStatus, getAuthStatus } from "../api/endpoints";
import { queryKeys } from "../lib/query-keys";
import { FULL_PAGE_CLASS, FULL_PAGE_TITLE_CLASS } from "./full-page-card";

// The card surface comes from the shared primitive rather than a hand-copied class list, so theme
// changes to Card reach these views too.
const CARD_CLASS = cn(cardVariants(), "flex w-full max-w-sm flex-col gap-4 p-6");

interface SignedOutPageProps {
  title: string;
  testId: string;
  /** Only called once `children` shows the form, so with the status it was drawn from. */
  onSubmit: (event: FormEvent, status: AuthStatus) => void;
  /** The form, once the server has said whether it has an account. */
  children: (status: AuthStatus) => ReactNode;
}

/** The frame of the login and setup pages: a centered form, or why the server can't take one. */
export function SignedOutPage({ title, testId, onSubmit, children }: SignedOutPageProps) {
  // Asked fresh on each visit: the account may have been created since, in another browser or on the server.
  const { data, error } = useQuery({
    queryKey: queryKeys.authStatus(),
    queryFn: getAuthStatus,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  return (
    <div className={FULL_PAGE_CLASS} data-testid={testId}>
      <form className={CARD_CLASS} onSubmit={(event) => data && onSubmit(event, data)}>
        <h1 className={FULL_PAGE_TITLE_CLASS}>{title}</h1>
        {error && <ErrorAlert data-testid="auth-status-error">{formErrorMessage(error)}</ErrorAlert>}
        {!error && !data && <Spinner />}
        {data && children(data)}
      </form>
    </div>
  );
}
