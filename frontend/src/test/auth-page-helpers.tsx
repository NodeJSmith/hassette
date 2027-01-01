/** Renders the login, setup and account pages against a server whose auth routes a test sets. */

import { http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import type { Account, ApiToken, AuthStatus } from "../api/endpoints";
import { renderWithAppState } from "./render-helpers";
import { server } from "./server";

/** Renders `page` at `path` and returns the paths visited, latest last. */
export function renderAt(path: string, page: ReactNode): { history: string[] } {
  const location = memoryLocation({ path, record: true });
  renderWithAppState(<Router hook={location.hook}>{page}</Router>);
  return { history: location.history };
}

export function withAuthStatus(status: AuthStatus): void {
  server.use(http.get("/api/auth/status", () => HttpResponse.json(status)));
}

export function withAccount(account: Account, tokens: ApiToken[] = []): void {
  server.use(
    http.get("/api/auth/account", () => HttpResponse.json(account)),
    http.get("/api/auth/tokens", () => HttpResponse.json(tokens)),
  );
}

type AuthMethod = "post" | "put" | "delete";

/** Answers one auth request with `body`, and returns the request bodies it got. */
export function recordRequests(method: AuthMethod, path: string, body: object = { status: "ok" }): unknown[] {
  const received: unknown[] = [];
  server.use(
    http[method](path, async ({ request }) => {
      const text = await request.text();
      received.push(text === "" ? null : JSON.parse(text));
      return HttpResponse.json(body);
    }),
  );
  return received;
}

/** Fails one auth request with a problem body. */
export function rejectRequests(method: AuthMethod, path: string, status: number, code: string, detail: string): void {
  server.use(http[method](path, () => HttpResponse.json({ status, code, detail }, { status })));
}
