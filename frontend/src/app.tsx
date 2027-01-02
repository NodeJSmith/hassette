import { QueryClientProvider } from "@tanstack/react-query";
import { type ComponentProps, lazy, Suspense, useEffect, useMemo, useState } from "react";
import { Toaster } from "sonner";
import { Redirect, Route, Router, Switch, useLocation, useSearch } from "wouter";

import { ConfigRejectedBanner, TelemetryDegradedBanner } from "./components/layout/alert-banner";
import { TopBarSlotContext } from "./components/layout/back-link";
import { ErrorBoundary } from "./components/layout/error-boundary";
import { JumpTo } from "./components/layout/jump-to";
import { Sidebar } from "./components/layout/sidebar";
import { TopBar } from "./components/layout/top-bar";
import { Spinner } from "./components/shared/spinner";
import { useServerUpdatePrompt } from "./hooks/use-server-update-prompt";
import { useTelemetryHealth } from "./hooks/use-telemetry-health";
import { useWebSocket } from "./hooks/use-websocket";
import { ROUTER_BASE } from "./lib/base-path";
import { focusInPageTarget } from "./lib/in-page-anchor";
import { createQueryClient } from "./lib/query-client";
import { AppsPage } from "./pages/apps";
import { DesignPage } from "./pages/design";
import { LoginPage } from "./pages/login";
import { LogsPage } from "./pages/logs";
import { NotFoundPage } from "./pages/not-found";
import { SessionExpiredPage } from "./pages/session-expired";
import { SetupPage } from "./pages/setup";
import { ELAPSED_TIME_TICK_MS, useAppStore } from "./state/store";
import {
  ACCOUNT_PATH,
  CONFIG_PATH,
  DIAGNOSTICS_PATH,
  HANDLERS_PATH,
  handlersRedirectPath,
  HOME_PATH,
  LOGIN_PATH,
  SETUP_PATH,
} from "./utils/app-routes";

// Loaded on first visit: nothing else needs these pages, and the entry chunk has a size budget (.size-limit.json).
const LazyAppDetailPage = lazy(() =>
  import("./pages/app-detail").then((module) => ({ default: module.AppDetailPage })),
);
const AccountPage = lazy(() => import("./pages/account").then((module) => ({ default: module.AccountPage })));
const ConfigPage = lazy(() => import("./pages/config").then((module) => ({ default: module.ConfigPage })));
const DiagnosticsPage = lazy(() =>
  import("./pages/diagnostics").then((module) => ({ default: module.DiagnosticsPage })),
);

function AppDetailPage(props: ComponentProps<typeof LazyAppDetailPage>) {
  return (
    <Suspense fallback={<Spinner />}>
      <LazyAppDetailPage {...props} />
    </Suspense>
  );
}

export const MAIN_CONTENT_ID = "main-content";
/** The skip link's click handler (a handler, built once): see `lib/in-page-anchor.ts`. */
const skipToMainContent = focusInPageTarget(MAIN_CONTENT_ID);
const SKIP_LINK_CLASS =
  "sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[var(--z-skip-link)] focus:rounded-md focus:border-2 focus:border-primary focus:bg-card focus:px-4 focus:py-2 focus:text-foreground";
const LAYOUT_CLASS =
  "relative grid min-h-dvh [grid-template-columns:var(--size-sidebar)_minmax(0,1fr)] max-sidebar:flex max-sidebar:flex-col";
// Lines the banners up with the page under them (`NewLookPage`), and takes no room while there are none.
const BANNERS_CLASS = "w-full max-w-[1140px] px-9 pt-3 empty:hidden max-mobile:px-3.5";
// `clip`, not `auto`: a scroll container here would stop the top bar sticking to the page.
const MAIN_CLASS = "flex min-w-0 flex-1 flex-col overflow-x-clip bg-card";

/** Routes are relative to the `<base href>` the backend injected (see `lib/base-path.ts`). */
export function App() {
  return (
    <Router base={ROUTER_BASE}>
      <AppShell />
    </Router>
  );
}

function AppShell() {
  const queryClient = useMemo(() => createQueryClient(), []);
  const theme = useAppStore((s) => s.theme);
  const sessionExpired = useAppStore((s) => s.sessionExpired);
  const [location] = useLocation();
  const [jumpOpen, setJumpOpen] = useState(false);
  const [topBarSlot, setTopBarSlot] = useState<HTMLElement | null>(null);

  useEffect(() => {
    const tickIfVisible = () => {
      if (!document.hidden) useAppStore.getState().incrementTick();
    };
    const id = setInterval(tickIfVisible, ELAPSED_TIME_TICK_MS);
    document.addEventListener("visibilitychange", tickIfVisible);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", tickIfVisible);
    };
  }, []);

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        setJumpOpen((prev) => !prev);
      }
    };
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, []);

  // An expired outer session (see SessionExpiredPage) replaces everything: every control would fail.
  if (sessionExpired) return <SessionExpiredPage />;

  // The login and setup views bypass the always-mounted shell entirely: WebSocketEffect and
  // TelemetryHealthEffect would immediately hit a rejected handshake / 401 against an
  // unauthenticated request, and the rejected-handshake redirect in use-websocket.ts would
  // send us right back here, looping. Sidebar/TopBar also fetch data that would 401.
  if (location === LOGIN_PATH || location === SETUP_PATH) {
    return (
      <QueryClientProvider client={queryClient}>
        <Toaster position="bottom-right" theme={theme} closeButton richColors />
        {location === LOGIN_PATH ? <LoginPage /> : <SetupPage />}
      </QueryClientProvider>
    );
  }

  return (
    <QueryClientProvider client={queryClient}>
      <>
        <WebSocketEffect />
        <TelemetryHealthEffect />
        <JumpTo open={jumpOpen} onClose={() => setJumpOpen(false)} mainContentId={MAIN_CONTENT_ID} />
        <Toaster position="bottom-right" theme={theme} closeButton richColors />

        {/* Skip link */}
        <a href={`#${MAIN_CONTENT_ID}`} onClick={skipToMainContent} className={SKIP_LINK_CLASS} data-testid="skip-link">
          Skip to main content
        </a>

        <div className={LAYOUT_CLASS} data-testid="layout">
          <Sidebar onOpenJump={() => setJumpOpen(true)} mainContentId={MAIN_CONTENT_ID} />
          <main className={MAIN_CLASS} id={MAIN_CONTENT_ID} tabIndex={-1}>
            <TopBar onOpenJump={() => setJumpOpen(true)} slotRef={setTopBarSlot} />
            <TopBarSlotContext.Provider value={topBarSlot}>
              <div className={BANNERS_CLASS}>
                {/* Diagnostics says it in its own headline. */}
                {location !== DIAGNOSTICS_PATH && <TelemetryDegradedBanner />}
                {/* The Config page's headline says the same. */}
                {location !== CONFIG_PATH && <ConfigRejectedBanner />}
              </div>
              <ErrorBoundary resetKey={location}>
                <Switch>
                  <Route path="/">
                    <Redirect to={HOME_PATH} />
                  </Route>
                  {(["listener", "job"] as const).map((kind) => [
                    <Route key={`${kind}-exec`} path={`/apps/:key/handlers/${kind}/:id/exec/:execId`}>
                      {(params: { key: string; id: string; execId: string }) => (
                        <AppDetailPage
                          params={{ key: params.key, handler: `${kind}/${params.id}`, execId: params.execId }}
                        />
                      )}
                    </Route>,
                    <Route key={kind} path={`/apps/:key/handlers/${kind}/:id`}>
                      {(params: { key: string; id: string }) => (
                        <AppDetailPage params={{ key: params.key, handler: `${kind}/${params.id}` }} />
                      )}
                    </Route>,
                  ])}
                  {(["code", "logs", "config"] as const).map((tab) => (
                    <Route key={tab} path={`/apps/:key/${tab}`}>
                      {(params: { key: string }) => <AppDetailPage params={{ key: params.key, tab }} />}
                    </Route>
                  ))}
                  {["/apps/:key/handlers", "/apps/:key/overview", "/apps/:key"].map((path) => (
                    <Route key={path} path={path}>
                      {(params: { key: string }) => <AppDetailPage params={{ key: params.key }} />}
                    </Route>
                  ))}
                  <Route path="/apps" component={AppsPage} />
                  <Route path={HANDLERS_PATH} component={HandlersRedirect} />
                  <Route path="/diagnostics">
                    <Suspense fallback={<Spinner />}>
                      <DiagnosticsPage />
                    </Suspense>
                  </Route>
                  <Route path="/logs" component={LogsPage} />
                  <Route path={CONFIG_PATH}>
                    <Suspense fallback={<Spinner />}>
                      <ConfigPage />
                    </Suspense>
                  </Route>
                  <Route path={ACCOUNT_PATH}>
                    <Suspense fallback={<Spinner />}>
                      <AccountPage />
                    </Suspense>
                  </Route>
                  <Route path="/design" component={DesignPage} />
                  <Route component={NotFoundPage} />
                </Switch>
              </ErrorBoundary>
            </TopBarSlotContext.Provider>
          </main>
        </div>
      </>
    </QueryClientProvider>
  );
}

/** Replaces the history entry, so Back doesn't land on the old address and bounce forward again. */
function HandlersRedirect() {
  return <Redirect to={handlersRedirectPath(useSearch())} replace />;
}

/** Side-effect component that wires up the WebSocket connection and its server-update reload prompt. */
function WebSocketEffect() {
  useWebSocket();
  useServerUpdatePrompt();
  return null;
}

/** Side-effect component that polls telemetry health status. */
function TelemetryHealthEffect() {
  useTelemetryHealth();
  return null;
}
