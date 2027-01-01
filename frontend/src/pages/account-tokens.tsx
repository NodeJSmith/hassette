import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";

import {
  type ApiToken,
  createApiToken,
  type CreatedToken,
  getApiTokens,
  replaceAddonToken,
  revokeApiToken,
} from "../api/endpoints";
import { NothingMatches, Panel } from "../components/new-look/panel";
import { ErrorAlert } from "../components/shared/error-alert";
import { FormField } from "../components/shared/form-field";
import { Spinner } from "../components/shared/spinner";
import { useAsyncAction } from "../hooks/use-async-action";
import { useCopy } from "../hooks/use-copy";
import { useFormSubmit } from "../hooks/use-form-submit";
import { queryKeys } from "../lib/query-keys";
import { useAppStore } from "../state/store";
import { dayLabel } from "../utils/day-time";

/** The longest name the server accepts (`MAX_TOKEN_NAME_LENGTH` in `hassette_wire`). */
export const MAX_TOKEN_NAME_LENGTH = 100;

/** The API tokens, with a form that creates one. */
export function AccountTokens() {
  const { data: tokens, isPending, error } = useQuery({ queryKey: queryKeys.apiTokens(), queryFn: getApiTokens });
  useAppStore((s) => s.tick); // keeps "today" and "yesterday" current

  return (
    <div className="flex flex-col gap-4">
      <p className="m-0 max-w-[62ch] text-[var(--look-ink-dim)]">
        For scripts and the Home Assistant integration. Each one has full access until it&rsquo;s revoked.
      </p>
      <CreateToken />
      {isPending && <Spinner />}
      {error && <ErrorAlert>{error.message}</ErrorAlert>}
      {tokens?.length === 0 && <NothingMatches>No API tokens</NothingMatches>}
      {tokens !== undefined && tokens.length > 0 && (
        <Panel testId="api-tokens">
          <ul className="m-0 list-none p-0">
            {tokens.map((token) => (
              <TokenRow key={token.id} token={token} nowMs={Date.now()} />
            ))}
          </ul>
        </Panel>
      )}
    </div>
  );
}

function CreateToken() {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [created, setCreated] = useState<CreatedToken | null>(null);
  const { submitting, error, submit } = useFormSubmit();

  const create = async () => {
    setCreated(await createApiToken(name));
    setName("");
    await queryClient.invalidateQueries({ queryKey: queryKeys.apiTokens() });
  };

  return (
    <Panel>
      <form className="flex flex-col gap-4 px-2 py-4" onSubmit={(event) => void submit(event, create)}>
        <div className="flex max-w-lg flex-wrap items-end gap-3">
          <div className="min-w-[200px] flex-1">
            <FormField
              label="Token name"
              autoComplete="off"
              maxLength={MAX_TOKEN_NAME_LENGTH}
              value={name}
              onChange={setName}
              data-testid="token-name-input"
            />
          </div>
          <Button type="submit" className="h-[42px]" disabled={submitting || name.trim() === ""}>
            {submitting ? "Creating…" : "Create token"}
          </Button>
        </div>
        {error && <ErrorAlert data-testid="create-token-error">{error}</ErrorAlert>}
        {created && <NewToken created={created} />}
      </form>
    </Panel>
  );
}

/** The one time a token's value is shown. */
function NewToken({ created }: { created: CreatedToken }) {
  const { copied, copy } = useCopy(created.token);
  return (
    <div role="status" data-testid="new-token">
      <p className="m-0 mb-1.5">
        Copy the token for <b>{created.info.name}</b> now. It isn&rsquo;t shown again.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <code className="[overflow-wrap:anywhere] select-all">{created.token}</code>
        <Button variant="outline" size="sm" onClick={() => void copy()} data-testid="copy-token">
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}

function tokenDates(token: ApiToken, nowMs: number): string {
  const used = token.last_used_at === null ? "never used" : `last used ${inSentence(token.last_used_at, nowMs)}`;
  return `Created ${inSentence(token.created_at, nowMs)}, ${used}`;
}

/** The day as it reads inside a sentence: "today", "Dec 24". */
function inSentence(ts: number, nowMs: number): string {
  return dayLabel(ts, nowMs).replace(/^(Today|Yesterday)$/, (day) => day.toLowerCase());
}

/** What ending a token's access is called, and what it does. The add-on's token is replaced instead of revoked. */
function endingWords(token: ApiToken) {
  return token.replaceable
    ? {
        verb: "Replace",
        doing: "Replacing…",
        done: "Token replaced",
        body: "Home Assistant gets a new token by itself. Anything else that uses the old one stops working.",
      }
    : { verb: "Revoke", doing: "Revoking…", done: "Token revoked", body: "Anything that uses it stops working." };
}

function TokenRow({ token, nowMs }: { token: ApiToken; nowMs: number }) {
  const queryClient = useQueryClient();
  const { loading, run } = useAsyncAction();
  const [confirming, setConfirming] = useState(false);
  const words = endingWords(token);

  const end = async () => {
    try {
      await (token.replaceable ? replaceAddonToken() : revokeApiToken(token.id));
      toast.success(words.done, { description: token.name });
    } catch (err) {
      toast.error(`Couldn't ${words.verb.toLowerCase()} the token`, {
        description: err instanceof Error ? err.message : undefined,
      });
    }
    await queryClient.invalidateQueries({ queryKey: queryKeys.apiTokens() });
  };

  return (
    <li
      className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 border-t border-[var(--look-line)] px-2 py-[9px] first:border-t-0"
      data-testid="api-token"
    >
      <span className="min-w-0">
        <span className="block text-[17px] font-semibold [overflow-wrap:anywhere]">{token.name}</span>
        <span className="block text-[var(--look-ink-dim)]">{tokenDates(token, nowMs)}</span>
      </span>
      <Button
        variant="outline"
        size="sm"
        disabled={loading}
        aria-label={`${words.verb} ${token.name}`}
        onClick={() => setConfirming(true)}
      >
        {loading ? words.doing : words.verb}
      </Button>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {words.verb} {token.name}?
            </AlertDialogTitle>
            <AlertDialogDescription>{words.body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction data-testid="confirm-end-token" onClick={() => void run(end)}>
              {words.verb}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </li>
  );
}
