import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import type * as React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { components } from "./api/generated-types";
import { App, MAIN_CONTENT_ID } from "./app";
import { useTelemetryHealth } from "./hooks/use-telemetry-health";
import { useWebSocket } from "./hooks/use-websocket";
import { useAppStore } from "./state/store";
import { createAppSummary, createInstance, createJob, createListener } from "./test/factories";
import { withManifests } from "./test/handlers";
import { server } from "./test/server";
import { LOGIN_PATH } from "./utils/app-routes";

type AppManifest = components["schemas"]["AppSummary"];

const SELECTORS = {
  layout: "[data-testid='layout']",
  topBar: "[data-testid='top-bar']",
} as const;

const JUMP_DIALOG_NAME = "Jump to";

// Mock wouter so we control routing without a real browser history.
//
// createWouterMock is imported dynamically inside the factory (instead of a static top-level
// import) because this file and `test/mock-wouter` are both direct children of `src/` — see the
// "Import-order hazard" note on createWouterMock's JSDoc for why that specific layout is unsafe
// with a plain import.
vi.mock("wouter", async () => {
  const { createWouterMock } = await import("./test/mock-wouter");
  return {
    ...createWouterMock({
      useLocation: vi.fn().mockReturnValue(["/", vi.fn()]),
      useSearch: vi.fn().mockReturnValue(""),
    }),
    Route: ({
      component: Component,
      children,
    }: {
      component?: React.FunctionComponent;
      children?: React.ReactNode;
    }) => {
      if (Component) return <Component />;
      if (children) return children;
      return null;
    },
    Redirect: () => null,
    Router: ({ children }: { children: unknown }) => children,
    Switch: ({ children }: { children: unknown }) => children,
  };
});
// Same "wouter" module mock instance used by App's own useLocation() call — grabbing the
// navigate function lets the Jump to tests assert on where it navigates.
const wouter = await import("wouter");
const mockNavigate = vi.fn();
const mockUseLocation = vi.mocked(wouter.useLocation);
mockUseLocation.mockReturnValue(["/", mockNavigate]);

vi.mock("./pages/apps", () => ({
  AppsPage: () => <div data-testid="apps-page">Apps</div>,
}));
vi.mock("./pages/logs", () => ({
  LogsPage: () => <div data-testid="logs-page">Logs</div>,
}));
vi.mock("./pages/config", () => ({
  ConfigPage: () => <div data-testid="config-page">Config</div>,
}));
vi.mock("./pages/not-found", () => ({
  NotFoundPage: () => <div data-testid="not-found-page">Not Found</div>,
}));
vi.mock("./pages/setup", () => ({
  SetupPage: () => <div data-testid="setup-page">Setup</div>,
}));
vi.mock("./pages/login", () => ({
  LoginPage: () => <div data-testid="login-page">Login</div>,
}));
vi.mock("./pages/app-detail", () => ({
  AppDetailPage: () => <div data-testid="app-detail-page">App Detail</div>,
}));

vi.mock("sonner", () => ({
  Toaster: () => null,
  toast: { success: vi.fn(), error: vi.fn(), loading: vi.fn(), dismiss: vi.fn() },
}));

// Mock hooks that make network/WS connections
vi.mock("./hooks/use-websocket", () => ({
  useWebSocket: vi.fn(),
}));
vi.mock("./hooks/use-telemetry-health", () => ({
  useTelemetryHealth: vi.fn(),
}));

// TopBar and TimePresetSelector call useQueryParams (useSearch from wouter).
// App tests render without a Router provider, so mock the hook.
vi.mock("./hooks/use-query-params", () => ({
  useQueryParams: () => ({ get: () => null, set: vi.fn() }),
}));

// TelemetryDegradedBanner is replaced with a spy to confirm app.tsx mounts it; its own signal
// behaviour is covered in alert-banner.test.tsx.
vi.mock("./components/layout/alert-banner", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./components/layout/alert-banner")>();
  return {
    ...actual,
    TelemetryDegradedBanner: () => <div data-testid="telemetry-degraded-banner-slot" />,
  };
});

describe("App — layout structure", () => {
  it("renders the layout container", () => {
    const { container } = render(<App />);
    expect(container.querySelector(SELECTORS.layout)).not.toBeNull();
  });

  it("renders a sidebar element inside layout", () => {
    const { container } = render(<App />);
    const layout = container.querySelector(SELECTORS.layout);
    expect(layout!.querySelector("aside")).not.toBeNull();
  });

  it("renders the main content area", () => {
    render(<App />);
    expect(screen.getByRole("main")).toBeDefined();
  });

  it("main content carries MAIN_CONTENT_ID for the skip link", () => {
    const { container } = render(<App />);
    const main = container.querySelector("main");
    expect(main!.getAttribute("id")).toBe(MAIN_CONTENT_ID);
  });

  it("renders a skip link", () => {
    render(<App />);
    const skipLink = screen.getByTestId("skip-link");
    expect(skipLink.getAttribute("href")).toBe(`#${MAIN_CONTENT_ID}`);
  });

  it("skip link moves focus to main content without navigating", () => {
    render(<App />);
    const skipLink = screen.getByTestId("skip-link");
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });

    act(() => {
      skipLink.dispatchEvent(click);
    });

    // Under a <base href>, following the bare `#id` href would leave the current route.
    expect(click.defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe(MAIN_CONTENT_ID);
  });
});

describe("App — session expired", () => {
  it("replaces the shell with the session-expired view", () => {
    act(() => useAppStore.getState().setSessionExpired());
    render(<App />);

    expect(screen.getByTestId("session-expired-page")).toBeTruthy();
    expect(screen.queryByTestId("skip-link")).toBeNull();
    expect(document.querySelector(SELECTORS.layout)).toBeNull();
  });
});

describe("App — TelemetryDegradedBanner in layout shell", () => {
  it("mounts TelemetryDegradedBanner inside the main content area", () => {
    render(<App />);
    const main = screen.getByRole("main");
    // The slot element proves app.tsx renders TelemetryDegradedBanner inside main
    const bannerSlot = main.querySelector("[data-testid='telemetry-degraded-banner-slot']");
    expect(bannerSlot).not.toBeNull();
  });
});

describe("App — visibilitychange tick recovery", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("registers a visibilitychange listener and dispatching it does not throw", () => {
    const addSpy = vi.spyOn(document, "addEventListener");
    render(<App />);

    const handlers = addSpy.mock.calls
      .filter((call) => call[0] === "visibilitychange")
      .map((call) => call[1] as EventListener);

    expect(handlers.length).toBeGreaterThan(0);

    Object.defineProperty(document, "hidden", { value: false, writable: true, configurable: true });

    // Smoke test only: the handler runs without error.
    act(() => {
      handlers.forEach((handler) => handler(new Event("visibilitychange")));
    });

    addSpy.mockRestore();
  });

  it("removes the visibilitychange listener on unmount", () => {
    const removeSpy = vi.spyOn(document, "removeEventListener");
    const { unmount } = render(<App />);

    unmount();

    const removed = removeSpy.mock.calls.some((call) => call[0] === "visibilitychange");
    expect(removed).toBe(true);

    removeSpy.mockRestore();
  });
});

function seedManifests(manifests: AppManifest[]) {
  withManifests(manifests, server);
}

describe("App — Jump to", () => {
  const pressShortcut = (user: ReturnType<typeof userEvent.setup>) => user.keyboard("{Meta>}k{/Meta}");

  it("opens on Cmd+K and closes on a second press", async () => {
    const user = userEvent.setup();
    render(<App />);

    await pressShortcut(user);
    expect(await screen.findByRole("dialog", { name: JUMP_DIALOG_NAME })).toBeDefined();

    await pressShortcut(user);
    expect(screen.queryByRole("dialog", { name: JUMP_DIALOG_NAME })).toBeNull();
  });

  it("opens from the top bar button and closes on Escape", async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByTestId("jump-to"));
    await screen.findByRole("dialog", { name: JUMP_DIALOG_NAME });
    await user.keyboard("{Escape}");

    expect(screen.queryByRole("dialog", { name: JUMP_DIALOG_NAME })).toBeNull();
  });

  it("lists pages and actions before anything is typed, and Enter picks the first", async () => {
    const user = userEvent.setup();
    seedManifests([createAppSummary({ app_key: "garage_app", display_name: "Garage App" })]);
    render(<App />);

    await pressShortcut(user);
    expect(await screen.findByText("Reload changed apps")).toBeDefined();
    expect(screen.queryByTestId("jump-result-app-garage_app")).toBeNull();
    await user.keyboard("{Enter}");

    expect(mockNavigate).toHaveBeenCalledWith("/apps");
  });

  it("finds apps, handlers, jobs and called entities", async () => {
    const user = userEvent.setup();
    seedManifests([createAppSummary({ app_key: "stair_lights", display_name: "Stair lights" })]);
    server.use(
      http.get("/api/bus/listeners", () =>
        HttpResponse.json([
          createListener({ listener_id: 42, app_key: "stair_lights", handler_method: "StairLights.light_stairs" }),
        ]),
      ),
      http.get("/api/scheduler/jobs", () =>
        HttpResponse.json([createJob({ job_id: 7, app_key: "stair_lights", job_name: "check_stairs" })]),
      ),
      http.get("/api/calls/targets", () =>
        HttpResponse.json([
          { kind: "entity", id: "light.stair_ceiling", name: "Stair ceiling", call_count: 7, last_called_ts: 1 },
        ]),
      ),
    );
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "stair");

    expect(await screen.findByTestId("jump-result-app-stair_lights")).toBeDefined();
    expect(await screen.findByTestId("jump-result-handler-42")).toBeDefined();
    expect(await screen.findByTestId("jump-result-job-7")).toBeDefined();
    const target = await screen.findByTestId("jump-result-target-entity-light.stair_ceiling");
    expect(target.textContent).toContain("Stair ceiling");
    expect(target.textContent).toContain("7 calls");

    await user.click(target);
    expect(mockNavigate).toHaveBeenCalledWith("/apps?target=entity%3Alight.stair_ceiling");
    expect(screen.queryByRole("dialog", { name: JUMP_DIALOG_NAME })).toBeNull();
  });

  it.each([
    ["cancel", 0],
    ["confirm", 1],
  ])("asks before reloading every app: %s", async (choice, reloads) => {
    const user = userEvent.setup();
    let requests = 0;
    server.use(
      http.post("/api/apps/reload", () => {
        requests += 1;
        return HttpResponse.json({ apps: [] });
      }),
    );
    render(<App />);

    const opener = screen.getByTestId("jump-to");
    await user.click(opener);
    await user.click(await screen.findByTestId("jump-result-action-reload-all"));
    const question = await screen.findByRole("alertdialog", { name: "Reload every app?" });
    expect(requests).toBe(0);
    await user.click(
      choice === "cancel"
        ? within(question).getByRole("button", { name: "Cancel" })
        : within(question).getByTestId("confirm-jump-action"),
    );

    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    await waitFor(() => expect(requests).toBe(reloads));
    expect(document.activeElement).toBe(opener);
  });

  it("opens a multi-instance app's handler on its own instance, and tells alike rows apart", async () => {
    const user = userEvent.setup();
    seedManifests([
      createAppSummary({
        app_key: "stair_lights",
        display_name: "Stair lights",
        instance_count: 2,
        instances: [
          createInstance({ app_key: "stair_lights", instance_name: "upper" }),
          createInstance({ app_key: "stair_lights", instance_name: "lower" }),
        ],
      }),
    ]);
    const handler = (listener_id: number, instance_name: string, topic: string) =>
      createListener({ listener_id, app_key: "stair_lights", instance_name, handler_method: "light_up", topic });
    server.use(
      http.get("/api/bus/listeners", () =>
        HttpResponse.json([
          handler(1, "upper", "binary_sensor.top"),
          handler(2, "upper", "binary_sensor.landing"),
          handler(3, "lower", "binary_sensor.bottom"),
        ]),
      ),
    );
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "light_up");

    const top = await screen.findByTestId("jump-result-handler-1");
    expect(top.textContent).toContain("Handler in Stair lights (upper), binary_sensor.top");
    const bottom = screen.getByTestId("jump-result-handler-3");
    expect(bottom.textContent).toBe("light_upHandler in Stair lights (lower)");

    await user.click(bottom);
    expect(mockNavigate).toHaveBeenCalledWith("/apps/stair_lights/handlers/listener/3?instance=lower");
  });

  it("says when handlers couldn't be searched, instead of that nothing matches", { timeout: 15_000 }, async () => {
    const user = userEvent.setup();
    server.use(http.get("/api/bus/listeners", () => new HttpResponse(null, { status: 503 })));
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "zzz");

    expect(await screen.findByText("Couldn't search handlers and jobs.", {}, { timeout: 8000 })).toBeDefined();
    expect(screen.queryByText("Nothing matches “zzz”.")).toBeNull();
  });

  it("returns focus to the button that opened it", async () => {
    const user = userEvent.setup();
    render(<App />);
    const button = screen.getByTestId("jump-to");

    await user.click(button);
    await screen.findByRole("dialog", { name: JUMP_DIALOG_NAME });
    await user.keyboard("{Escape}");

    await vi.waitFor(() => expect(document.activeElement).toBe(button));
  });

  it("finds apps that share a display name by that name, listed by their keys", async () => {
    const user = userEvent.setup();
    seedManifests([
      createAppSummary({ app_key: "upstairs", display_name: "Lighting" }),
      createAppSummary({ app_key: "downstairs", display_name: "Lighting" }),
    ]);
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "lighting");

    expect((await screen.findByTestId("jump-result-app-upstairs")).textContent).toBe("upstairs");
    expect(screen.getByTestId("jump-result-app-downstairs").textContent).toBe("downstairs");
  });

  it("says so when nothing matches", async () => {
    const user = userEvent.setup();
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "zzz");

    expect(await screen.findByText("Nothing matches “zzz”.")).toBeDefined();
    expect(screen.getByText("No calls to a matching entity in the recorded history")).toBeDefined();
  });

  it("says which time range the calls were searched in", async () => {
    const user = userEvent.setup();
    useAppStore.setState({ restartEpochSeconds: 1000 });
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "zzz");

    expect(await screen.findByText("No calls to a matching entity since the last restart")).toBeDefined();
  });

  it("says so when the entity search fails", { timeout: 15_000 }, async () => {
    const user = userEvent.setup();
    server.use(http.get("/api/calls/targets", () => new HttpResponse(null, { status: 503 })));
    render(<App />);

    await pressShortcut(user);
    await user.type(await screen.findByTestId("jump-input"), "zzz");

    // The query retries a server error twice before giving up.
    expect(await screen.findByText("Couldn't search entities.", {}, { timeout: 8000 })).toBeDefined();
  });

  it("does not fetch registrations until it opens", async () => {
    let calls = 0;
    server.use(
      http.get("/api/bus/listeners", () => {
        calls++;
        return HttpResponse.json([]);
      }),
    );
    mockUseLocation.mockReturnValue(["/logs", vi.fn()]);
    render(<App />);
    await screen.findByTestId("logs-page");
    expect(calls).toBe(0);

    await pressShortcut(userEvent.setup());
    await waitFor(() => expect(calls).toBe(1));
  });
});

describe("App — /login route", () => {
  afterEach(() => {
    // Restore the module-wide default location used by every other describe block in this file.
    mockUseLocation.mockReturnValue(["/", mockNavigate]);
  });

  it("renders LoginPage instead of the normal shell", () => {
    mockUseLocation.mockReturnValue([LOGIN_PATH, vi.fn()]);

    const { container } = render(<App />);

    expect(screen.getByTestId("login-page")).not.toBeNull();
    expect(container.querySelector(SELECTORS.layout)).toBeNull();
    expect(container.querySelector(SELECTORS.topBar)).toBeNull();
  });

  it("does not mount WebSocketEffect or TelemetryHealthEffect", () => {
    mockUseLocation.mockReturnValue([LOGIN_PATH, vi.fn()]);
    vi.mocked(useWebSocket).mockClear();
    vi.mocked(useTelemetryHealth).mockClear();

    render(<App />);

    // WebSocketEffect/TelemetryHealthEffect call these hooks; if either component were mounted
    // on /login it would 401/reject-handshake before the operator has a credential (see the
    // comment above App()'s early return in app.tsx).
    expect(useWebSocket).not.toHaveBeenCalled();
    expect(useTelemetryHealth).not.toHaveBeenCalled();
  });

  it("mounts WebSocketEffect and TelemetryHealthEffect on other routes", () => {
    mockUseLocation.mockReturnValue(["/", vi.fn()]);
    vi.mocked(useWebSocket).mockClear();
    vi.mocked(useTelemetryHealth).mockClear();

    render(<App />);

    expect(useWebSocket).toHaveBeenCalled();
    expect(useTelemetryHealth).toHaveBeenCalled();
  });
});

describe("App — failed apps", () => {
  it("leaves a failed app to the Apps page", async () => {
    seedManifests([createAppSummary({ app_key: "failed_app", display_name: "Failed App", status: "failed" })]);
    mockUseLocation.mockReturnValue(["/logs", vi.fn()]);
    render(<App />);
    await screen.findByTestId("logs-page");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
