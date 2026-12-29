import { beforeEach, describe, expect, it, vi } from "vitest";

import { createAppSummary, createInstance, restartEpochFor } from "../test/factories";
import { createWouterMock } from "../test/mock-wouter";
import { renderWithAppState } from "../test/render-helpers";
import type { AppDetailTab } from "../utils/app-routes";
import { AppDetailPage } from "./app-detail";
import { setupApi } from "./app-detail.test-helpers";

// Mutable search string for tests that need to control query params
let mockSearchString = "";
const mockNavigate = vi.fn();

// Stub wouter navigation
vi.mock("wouter", () =>
  createWouterMock({
    useLocation: () => ["/apps/test_app", mockNavigate],
    useSearch: () => mockSearchString,
  }),
);

// Stub child components not under test. Shared stub factories live in app-detail.test-helpers —
// imported dynamically (not as a static top-level import) because these vi.mock factories run
// while this file's own real "./app-detail" import is still resolving, and a static import here
// would be in the TDZ at that point.
vi.mock("../components/shared/error-banner", async () =>
  (await import("./app-detail.test-helpers")).createErrorBannerStub(),
);
vi.mock("../components/app-detail/handlers-tab", async () =>
  (await import("./app-detail.test-helpers")).createHandlersTabStub(),
);
vi.mock("../components/app-detail/code-tab", async () =>
  (await import("./app-detail.test-helpers")).createCodeTabStub(),
);
vi.mock("../components/app-detail/config-tab", async () =>
  (await import("./app-detail.test-helpers")).createConfigTabStub(),
);
vi.mock("../components/app-detail/overview-tab", async () =>
  (await import("./app-detail.test-helpers")).createOverviewTabStub(),
);
vi.mock("../components/shared/log-table", async () => (await import("./app-detail.test-helpers")).createLogTableStub());
vi.mock("../components/shared/spinner", async () => (await import("./app-detail.test-helpers")).createSpinnerStub());

const mockCorrectUrl = vi.fn();
vi.mock("../hooks/use-correct-url", () => ({
  useCorrectUrl: () => mockCorrectUrl,
}));

function renderPage(params: { key: string; tab?: AppDetailTab; handler?: string }) {
  return renderWithAppState(<AppDetailPage params={params} />, {
    storeOverrides: { restartEpochSeconds: restartEpochFor(120) },
  });
}

describe("AppDetailPage header", () => {
  beforeEach(() => {
    mockSearchString = "";
    mockNavigate.mockClear();
    vi.clearAllMocks();
  });

  it("renders app_key in the header", async () => {
    const manifest = createAppSummary({ app_key: "test_app", display_name: "Motion Sensor App" });
    setupApi(manifest);
    const { findByTestId } = renderPage({ key: "test_app" });
    expect((await findByTestId("app-title")).textContent).toContain("test_app");
  });

  it("renders action buttons", async () => {
    setupApi(createAppSummary());
    const { findByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("action-buttons")).toBeDefined();
  });

  it("renders error display for failed app with error_message", async () => {
    const manifest = createAppSummary({
      status: "failed",
      error_message: "Module not found: light_controller",
      error_traceback: null,
    });
    setupApi(manifest);
    const { findByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("error-display")).toBeDefined();
  });

  it("does not render error display when app has no error_message", async () => {
    const manifest = createAppSummary({ error_message: null });
    setupApi(manifest);
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    // Wait for data to load before asserting absence
    await findByTestId("app-title");
    expect(queryByTestId("error-display")).toBeNull();
  });

  it("renders no-autostart badge when autostart is false", async () => {
    const manifest = createAppSummary({ autostart: false });
    setupApi(manifest);
    const { findByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("no-autostart-badge")).toBeDefined();
  });

  it("does not render no-autostart badge when autostart is true", async () => {
    const manifest = createAppSummary({ autostart: true });
    setupApi(manifest);
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    await findByTestId("app-title");
    expect(queryByTestId("no-autostart-badge")).toBeNull();
  });

  it("shows filename and class name in subtitle meta", async () => {
    const manifest = createAppSummary({
      app_key: "test_app",
      filename: "apps/test_app.py",
      class_name: "TestApp",
    });
    setupApi(manifest);
    const { findByTestId } = renderPage({ key: "test_app" });
    const subtitleMeta = await findByTestId("app-subtitle-meta");
    expect(subtitleMeta.textContent).toContain("apps/test_app.py");
    expect(subtitleMeta.textContent).toContain("TestApp");
  });

  it("falls back to app-level action buttons when the requested instance is not in the manifest", async () => {
    // The requested name matches no instance in the manifest, so there is nothing to scope
    // the actions to until the URL correction drops the param.
    const manifest = createAppSummary({
      app_key: "test_app",
      instance_count: 2,
      instances: [createInstance({ instance_name: "primary" }), createInstance({ instance_name: "backup" })],
    });
    setupApi(manifest);
    mockSearchString = "?instance=missing";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    await findByTestId("app-title");
    // App-level testid and aria-label (no instance suffix/name) — not the blank-name
    // instance-scoped variant ("Stop instance ''").
    const stopButton = await findByTestId("btn-stop-test_app");
    expect(stopButton.getAttribute("aria-label")).toBe("Stop app");
    expect(queryByTestId("btn-stop-test_app-missing")).toBeNull();
  });

  it("keeps instance-scoped actions when a sibling instance is stopped (not app-level)", async () => {
    // A sibling instance being stopped must not make instance_count drop below 2 — a
    // stopped-but-still-configured instance stays a STOPPED entry in `instances`, not
    // omitted. If instance_count fell to 1 here, Stop/Reload would silently fall through
    // to the app-level endpoint and affect every configured instance, not just the one
    // shown on this page.
    const manifest = createAppSummary({
      app_key: "test_app",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "primary", status: "running" }),
        createInstance({ instance_name: "backup", status: "stopped" }),
      ],
    });
    setupApi(manifest);
    mockSearchString = "instance=primary";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    await findByTestId("app-title");
    const stopButton = await findByTestId("btn-stop-test_app-primary");
    expect(stopButton.getAttribute("aria-label")).toBe("Stop instance 'primary'");
    expect(queryByTestId("btn-stop-test_app")).toBeNull();
  });

  it("hides the instance Start button when the parent app is blocked", async () => {
    // Regression test for the P1 finding on PR #1873: a blocked app's not-yet-tracked
    // instances still report a synthetic "stopped" status (see build_manifest_info()), which
    // would otherwise make CAN_START show a Start button for an instance page for an app the
    // exclusive-app filter excluded. The backend guards this too (AppLifecycleService rejects
    // starts for blocked apps) — this covers the UI side.
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "blocked",
      block_reason: "only_app",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "primary", status: "stopped" }),
        createInstance({ instance_name: "backup", status: "stopped" }),
      ],
    });
    setupApi(manifest);
    mockSearchString = "instance=primary";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    await findByTestId("app-title");
    expect(queryByTestId("btn-start-test_app-primary")).toBeNull();
  });

  it("shows the instance Start button for a stopped instance when the parent app is not blocked", async () => {
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "degraded",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "primary", status: "stopped" }),
        createInstance({ instance_name: "backup", status: "running" }),
      ],
    });
    setupApi(manifest);
    mockSearchString = "instance=primary";
    const { findByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("btn-start-test_app-primary")).toBeDefined();
  });

  it("shows Stop (not Start) for a disabled app's transiently-running instance", async () => {
    // Regression test for the P2 finding on PR #1873 (follow-up to the blocked-app fix
    // above): the backend explicitly permits a transient start of a disabled app's instance
    // (CAN_START.disabled is true on purpose), unlike "blocked" which the backend rejects
    // outright. Once that instance is running, the action status must reflect "running" — not
    // freeze on "disabled" and hide Stop/Reload forever.
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "disabled",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "primary", status: "running" }),
        createInstance({ instance_name: "backup", status: "stopped" }),
      ],
    });
    setupApi(manifest);
    mockSearchString = "instance=primary";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("btn-stop-test_app-primary")).toBeDefined();
    expect(queryByTestId("btn-start-test_app-primary")).toBeNull();
  });

  it.each([
    {
      status: "running" as const,
      hidden: ["btn-reload-test_app-orphan", "btn-start-test_app-orphan"],
      shown: "btn-stop-test_app-orphan",
    },
    { status: "failed" as const, hidden: ["btn-start-test_app-orphan"], shown: null },
  ])("withholds start/reload for a $status instance no longer in the config", async ({ status, hidden, shown }) => {
    // An orphan left behind by a config shrink: the backend 404s start/reload for it and only
    // admits stop (see _orphan_instance_permitted), so those buttons must not be offered.
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "running",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "primary", status: "running" }),
        createInstance({ instance_name: "orphan", status, in_current_config: false }),
      ],
    });
    setupApi(manifest);
    mockSearchString = "instance=orphan";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("not-in-config-badge")).toBeDefined();
    if (shown) expect(await findByTestId(shown)).toBeDefined();
    for (const id of hidden) expect(queryByTestId(id)).toBeNull();
  });

  it("does not show the 'not in config' badge for a configured instance", async () => {
    const manifest = createAppSummary({
      app_key: "test_app",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "primary", status: "running" }),
        createInstance({ instance_name: "backup", status: "running" }),
      ],
    });
    setupApi(manifest);
    mockSearchString = "instance=backup";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("btn-reload-test_app-backup")).toBeDefined();
    expect(queryByTestId("not-in-config-badge")).toBeNull();
  });

  it("marks an app removed from config and offers no actions for it", async () => {
    // Lists leave a removed app out, but a direct link still opens its detail page; a stopped
    // pill with a Start button would read as an app that can be started.
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "stopped",
      instance_count: 0,
      in_current_config: false,
    });
    setupApi(manifest);
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("not-in-config-badge")).toBeDefined();
    expect(queryByTestId("btn-start-test_app")).toBeNull();
  });

  it("offers no app-level Start for a removed app with a flagged instance", async () => {
    // A flagged removed app is listed as failed, and CAN_START would offer Start, which the
    // backend rejects for an app with no manifest.
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "failed",
      instance_count: 1,
      instances: [createInstance({ instance_name: "test_app", status: "failed", in_current_config: false })],
      in_current_config: false,
      needs_restart_count: 1,
    });
    setupApi(manifest);
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("not-in-config-badge")).toBeDefined();
    expect(queryByTestId("btn-start-test_app")).toBeNull();
  });

  it("keeps Stop on an instance page of a removed app that still tracks several instances", async () => {
    const manifest = createAppSummary({
      app_key: "test_app",
      status: "failed",
      instance_count: 2,
      instances: [
        createInstance({ instance_name: "hung", status: "failed", in_current_config: false }),
        createInstance({ instance_name: "live", status: "running", in_current_config: false }),
      ],
      in_current_config: false,
      needs_restart_count: 1,
    });
    setupApi(manifest);
    mockSearchString = "instance=live";
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("btn-stop-test_app-live")).toBeDefined();
    expect(queryByTestId("btn-start-test_app-live")).toBeNull();
  });

  it("does not mark a configured app as removed", async () => {
    setupApi(createAppSummary({ app_key: "test_app", status: "stopped" }));
    const { findByTestId, queryByTestId } = renderPage({ key: "test_app" });
    expect(await findByTestId("btn-start-test_app")).toBeDefined();
    expect(queryByTestId("not-in-config-badge")).toBeNull();
  });
});
