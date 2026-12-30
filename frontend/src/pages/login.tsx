import { useState } from "react";
import { useLocation } from "wouter";

import { ErrorAlert } from "@/components/shared/error-alert";
import { Button } from "@/components/ui/button";
import { cardVariants } from "@/components/ui/card";
import { cn } from "@/lib/utils";

import { postSession } from "../api/client";
import { useDocumentTitle } from "../hooks/use-document-title";
import { HOME_PATH } from "../utils/app-routes";
import { FULL_PAGE_CLASS, FULL_PAGE_TITLE_CLASS } from "./full-page-card";

// The card surface comes from the shared primitive rather than a hand-copied class list, so
// theme changes to Card reach the login view too. The element stays a <form>, which is why
// cardVariants() is composed here instead of rendering <Card>.
const CARD_CLASS = cn(cardVariants(), "flex w-full max-w-sm flex-col gap-4 p-6");
const LABEL_CLASS = "text-sm font-medium text-[var(--look-ink-detail)]";
const INPUT_CLASS =
  "w-full rounded-md border border-[var(--look-edge)] bg-[var(--look-page)] px-3 py-2 text-sm text-[var(--look-ink)] outline-none transition-colors focus-visible:border-[var(--look-accent)] focus-visible:ring-2 focus-visible:ring-[var(--look-accent-bg)]";

export function LoginPage() {
  useDocumentTitle("Log in");
  const [, navigate] = useLocation();
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (submitting) return;

    setError(null);
    setSubmitting(true);
    const result = await postSession(token);
    setSubmitting(false);

    if (result.ok) {
      navigate(HOME_PATH);
    } else {
      setError(result.message);
    }
  }

  return (
    <div className={FULL_PAGE_CLASS} data-testid="login-page">
      <form className={CARD_CLASS} onSubmit={(e) => void handleSubmit(e)}>
        <h1 className={FULL_PAGE_TITLE_CLASS}>Log in</h1>
        <p className="text-sm text-[var(--look-ink-detail)]">
          Paste the token from the <code>.web_api_token</code> file in Hassette&rsquo;s data folder. The startup log
          says where the file is. If you set <code>web_api.auth_token</code> yourself, paste that instead.
        </p>
        <div className="flex flex-col gap-1">
          <label htmlFor="login-token" className={LABEL_CLASS}>
            Token
          </label>
          <input
            id="login-token"
            type="password"
            autoComplete="current-password"
            className={INPUT_CLASS}
            value={token}
            onChange={(e) => setToken(e.target.value)}
            data-testid="login-token-input"
            required
          />
        </div>
        {error && <ErrorAlert data-testid="login-error">{error}</ErrorAlert>}
        <Button type="submit" disabled={submitting || token.length === 0}>
          {submitting ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </div>
  );
}
