import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { ActionResponse } from "../../api/endpoints";
import { planActions } from "../../utils/instances";
import { type ActionButtonStatusKey } from "../../utils/status";
import { ActionButtons } from "./action-buttons";

// Mock the API endpoints — we test the component logic, not the network.
vi.mock("../../api/endpoints", () => ({
  startApp: vi.fn(),
  stopApp: vi.fn(),
  reloadApp: vi.fn(),
  startInstance: vi.fn(),
  stopInstance: vi.fn(),
  reloadInstance: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

const endpoints = await import("../../api/endpoints");
const startApp = vi.mocked(endpoints.startApp);
const stopApp = vi.mocked(endpoints.stopApp);
const reloadApp = vi.mocked(endpoints.reloadApp);
const startInstance = vi.mocked(endpoints.startInstance);
const stopInstance = vi.mocked(endpoints.stopInstance);
const reloadInstance = vi.mocked(endpoints.reloadInstance);

// Import after mock so the spy reference is captured.
const { toast } = await import("sonner");

/** The buttons the header shows for a single-instance app, or for a picked instance of an app with several. */
function Buttons({
  status,
  instance,
  instanceOrphaned = false,
}: {
  status: ActionButtonStatusKey;
  instance?: string;
  instanceOrphaned?: boolean;
}) {
  const only = {
    name: instance ?? "MyApp.0",
    status: status as "running",
    needsRestart: false,
    inConfig: !instanceOrphaned,
  };
  const actions = planActions({
    appKey: "my_app",
    instances: [only],
    picked: instance,
    status,
    several: instance !== undefined,
    blocked: status === "blocked",
    removed: false,
  });
  return <ActionButtons appKey="my_app" actions={actions} />;
}

describe("ActionButtons", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("keeps the pressed button, saying what's running, while the app's status moves", async () => {
    let finish = (_: ActionResponse) => {};
    startApp.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const user = userEvent.setup();
    const { getByTestId, rerender, queryByTestId } = render(<Buttons status="stopped" />);

    await user.click(getByTestId("btn-start-my_app"));
    rerender(<Buttons status="starting" />);

    const button = getByTestId("btn-start-my_app") as HTMLButtonElement;
    expect(button.textContent).toBe("Starting…");
    expect(button.disabled).toBe(true);

    finish({ app_key: "my_app", action: "start", instance_name: null, outcomes: [] });
    await waitFor(() => expect(queryByTestId("btn-start-my_app")).toBeNull());
  });

  // -- Button visibility by status --

  it("shows Start when status is stopped", () => {
    const { getByTestId, queryByTestId } = render(<Buttons status="stopped" />);
    expect(getByTestId("btn-start-my_app")).toBeDefined();
    expect(queryByTestId("btn-stop-my_app")).toBeNull();
    expect(queryByTestId("btn-reload-my_app")).toBeNull();
  });

  it("shows Start when status is failed", () => {
    const { getByTestId, queryByTestId } = render(<Buttons status="failed" />);
    expect(getByTestId("btn-start-my_app")).toBeDefined();
    expect(queryByTestId("btn-stop-my_app")).toBeNull();
  });

  it("shows Start when status is disabled", () => {
    const { getByTestId } = render(<Buttons status="disabled" />);
    expect(getByTestId("btn-start-my_app")).toBeDefined();
  });

  it("shows Stop and Reload when status is running", () => {
    const { getByTestId, queryByTestId } = render(<Buttons status="running" />);
    expect(queryByTestId("btn-start-my_app")).toBeNull();
    expect(getByTestId("btn-stop-my_app")).toBeDefined();
    expect(getByTestId("btn-reload-my_app")).toBeDefined();
  });

  it("shows Stop and Reload (not Start) when status is degraded", () => {
    const { getByTestId, queryByTestId } = render(<Buttons status="degraded" />);
    expect(queryByTestId("btn-start-my_app")).toBeNull();
    expect(getByTestId("btn-stop-my_app")).toBeDefined();
    expect(getByTestId("btn-reload-my_app")).toBeDefined();
  });

  it("shows no buttons for unknown statuses like starting", () => {
    const { queryByTestId } = render(<Buttons status="starting" />);
    expect(queryByTestId("btn-start-my_app")).toBeNull();
    expect(queryByTestId("btn-stop-my_app")).toBeNull();
    expect(queryByTestId("btn-reload-my_app")).toBeNull();
  });

  // -- Action execution --

  it("calls startApp and disables button during loading", async () => {
    const user = userEvent.setup();
    // A controlled promise, rather than mockResolvedValue's already-settled promise, is needed
    // here: userEvent.click() internally awaits several microtask turns, so by the time it
    // resolves an already-settled mock promise would have flipped `loading` back to false
    // already, making the mid-flight "disabled while loading" state unobservable.
    let resolveStart: (value: ActionResponse) => void;
    startApp.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveStart = resolve;
        }),
    );

    const { getByTestId } = render(<Buttons status="stopped" />);

    const btn = getByTestId("btn-start-my_app") as HTMLButtonElement;
    expect(btn.disabled).toBe(false);

    const clickPromise = user.click(btn);
    await waitFor(() => expect(btn.disabled).toBe(true));
    expect(startApp).toHaveBeenCalledWith("my_app");

    resolveStart!({ app_key: "my_app", action: "start", instance_name: null, outcomes: [] });
    await clickPromise;

    await waitFor(() => {
      expect(btn.disabled).toBe(false);
    });

    expect(toast.success).toHaveBeenCalledWith("App 'my_app' started");
  });

  it("calls stopApp when Stop is clicked", async () => {
    const user = userEvent.setup();
    stopApp.mockResolvedValue({ app_key: "my_app", action: "stop", instance_name: null, outcomes: [] });

    const { getByTestId } = render(<Buttons status="running" />);

    await user.click(getByTestId("btn-stop-my_app"));
    await user.click(screen.getByTestId("confirm-btn-danger"));
    expect(stopApp).toHaveBeenCalledWith("my_app");

    await waitFor(() => {
      expect((getByTestId("btn-stop-my_app") as HTMLButtonElement).disabled).toBe(false);
    });

    expect(toast.success).toHaveBeenCalledWith("App 'my_app' stopped");
  });

  it("calls reloadApp when Reload is clicked", async () => {
    const user = userEvent.setup();
    reloadApp.mockResolvedValue({ app_key: "my_app", action: "reload", instance_name: null, outcomes: [] });

    const { getByTestId } = render(<Buttons status="running" />);

    await user.click(getByTestId("btn-reload-my_app"));
    expect(reloadApp).toHaveBeenCalledWith("my_app");

    await waitFor(() => {
      expect((getByTestId("btn-reload-my_app") as HTMLButtonElement).disabled).toBe(false);
    });

    expect(toast.success).toHaveBeenCalledWith("App 'my_app' reloaded");
  });

  it("shows a note that several instances' successes carry once", async () => {
    const user = userEvent.setup();
    const outcome = {
      result: "succeeded",
      needs_restart: false,
      reason: "newer code on disk",
      left_stopped: false,
      unchanged: false,
    } as const;
    reloadApp.mockResolvedValue({
      app_key: "my_app",
      action: "reload",
      instance_name: null,
      outcomes: [
        { ...outcome, instance_name: "kitchen" },
        { ...outcome, instance_name: "den" },
      ],
    });

    const { getByTestId } = render(<Buttons status="running" />);
    await user.click(getByTestId("btn-reload-my_app"));

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith("kitchen and den of 'my_app' reloaded", {
        description: "newer code on disk",
      });
    });
  });

  const reloaded = (instance_name: string) =>
    ({
      instance_name,
      result: "succeeded",
      needs_restart: false,
      reason: null,
      left_stopped: false,
      unchanged: false,
    }) as const;
  const leftStopped = (instance_name: string) => ({
    ...reloaded(instance_name),
    reason: "it was stopped on purpose",
    left_stopped: true,
  });

  async function reloadAnswering(outcomes: ActionResponse["outcomes"]) {
    reloadApp.mockResolvedValue({ app_key: "my_app", action: "reload", instance_name: null, outcomes });
    const { getByTestId } = render(<Buttons status="running" />);
    await userEvent.setup().click(getByTestId("btn-reload-my_app"));
  }

  it("says a reload left the app stopped, rather than reloaded", async () => {
    await reloadAnswering([leftStopped("MyApp.0")]);

    await waitFor(() => {
      expect(toast.info).toHaveBeenCalledWith("App 'my_app' left stopped", {
        description: "it was stopped on purpose",
      });
    });
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("names every instance a reload left stopped when it started none", async () => {
    await reloadAnswering([leftStopped("kitchen"), leftStopped("den")]);

    await waitFor(() => {
      expect(toast.info).toHaveBeenCalledWith("App 'my_app' left stopped", {
        description: "kitchen and den left stopped",
      });
    });
  });

  it("names the instance left stopped beside the ones it reloaded", async () => {
    await reloadAnswering([leftStopped("kitchen"), reloaded("den")]);

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith("den of 'my_app' reloaded", {
        description: "kitchen left stopped",
      });
    });
  });

  it("names the instance left stopped when another failed", async () => {
    reloadApp.mockRejectedValue(
      new ApiError(500, "Internal Server Error", "reloaded 1 of 3", "action_failed", [
        leftStopped("kitchen"),
        reloaded("den"),
        { ...reloaded("porch"), result: "failed", reason: "no such entity" },
      ]),
    );
    render(<Buttons status="running" />);
    await userEvent.setup().click(screen.getByTestId("btn-reload-my_app"));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith(
        "Failed to reload 1 of 3 instances of 'my_app'",
        expect.objectContaining({ description: "porch: no such entity\nReloaded: den.\nkitchen left stopped." }),
      );
    });
  });

  it("names only the instances a start started, whatever the others' reason says", async () => {
    startApp.mockResolvedValue({
      app_key: "my_app",
      action: "start",
      instance_name: null,
      outcomes: [{ ...reloaded("kitchen"), reason: "was up before this", unchanged: true }, reloaded("den")],
    });
    render(<Buttons status="stopped" />);
    await userEvent.setup().click(screen.getByTestId("btn-start-my_app"));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("den of 'my_app' started"));
  });

  // -- Error handling --

  it("lists each instance that failed and why, then the ones that didn't", async () => {
    const user = userEvent.setup();
    const outcome = { needs_restart: false, result: "failed", left_stopped: false, unchanged: false } as const;
    reloadApp.mockRejectedValue(
      new ApiError(500, "Internal Server Error", "reloaded 1 of 3", "action_failed", [
        { ...outcome, instance_name: "kitchen", reason: "no such entity" },
        { ...outcome, instance_name: "hall", result: "succeeded", reason: null },
        { ...outcome, instance_name: "porch", result: "refused", reason: null },
      ]),
    );

    render(<Buttons status="running" />);
    await user.click(screen.getByTestId("btn-reload-my_app"));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.error).toHaveBeenCalledWith(
      "Failed to reload 2 of 3 instances of 'my_app'",
      expect.objectContaining({
        description: "kitchen: no such entity\nporch: needs a Hassette restart\nReloaded: hall.",
      }),
    );
  });

  it("toasts error and re-enables button when action fails", async () => {
    const user = userEvent.setup();
    startApp.mockRejectedValue(new Error("Connection refused"));

    const { getByTestId } = render(<Buttons status="stopped" />);

    const btn = getByTestId("btn-start-my_app") as HTMLButtonElement;
    await user.click(btn);

    await waitFor(() => {
      expect(btn.disabled).toBe(false);
    });

    expect(toast.error).toHaveBeenCalledWith("Failed to start 'my_app': Connection refused");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("toasts stringified error for non-Error throws", async () => {
    const user = userEvent.setup();
    startApp.mockRejectedValue("raw string error");

    const { getByTestId } = render(<Buttons status="stopped" />);

    const btn = getByTestId("btn-start-my_app") as HTMLButtonElement;
    await user.click(btn);

    await waitFor(() => {
      expect(btn.disabled).toBe(false);
    });

    expect(toast.error).toHaveBeenCalledWith("Failed to start 'my_app': raw string error");
  });

  it("ignores second click while first action is in-flight", async () => {
    const user = userEvent.setup();
    let resolveAction!: (value: ActionResponse) => void;
    startApp.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveAction = resolve;
        }),
    );

    const { getByTestId } = render(<Buttons status="stopped" />);

    const btn = getByTestId("btn-start-my_app") as HTMLButtonElement;

    // First click — starts the action
    await user.click(btn);
    expect(startApp).toHaveBeenCalledTimes(1);

    // Second click while first is still in-flight — should be ignored
    await user.click(btn);
    expect(startApp).toHaveBeenCalledTimes(1);

    // Resolve the pending action to clean up
    resolveAction({ app_key: "my_app", action: "start", instance_name: null, outcomes: [] });
    await waitFor(() => {
      expect(btn.disabled).toBe(false);
    });

    // Only the action that actually ran toasts
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  // -- Stop confirmation dialog --

  it("opens a confirm dialog instead of stopping immediately when is set", async () => {
    const user = userEvent.setup();
    render(<Buttons status="running" />);

    await user.click(screen.getByTestId("btn-stop-my_app"));

    expect(screen.getByRole("alertdialog")).toBeDefined();
    expect(screen.getByText("Stop 'my_app'? It will stop processing events until restarted.")).toBeDefined();
    expect(stopApp).not.toHaveBeenCalled();
  });

  it("calls stopApp when the confirm dialog's Stop action is confirmed", async () => {
    const user = userEvent.setup();
    stopApp.mockResolvedValue({ app_key: "my_app", action: "stop", instance_name: null, outcomes: [] });

    render(<Buttons status="running" />);

    await user.click(screen.getByTestId("btn-stop-my_app"));
    await user.click(screen.getByTestId("confirm-btn-danger"));

    expect(stopApp).toHaveBeenCalledWith("my_app");
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(toast.success).toHaveBeenCalledWith("App 'my_app' stopped");
  });

  it("does not call stopApp when the confirm dialog is cancelled", async () => {
    const user = userEvent.setup();
    render(<Buttons status="running" />);

    await user.click(screen.getByTestId("btn-stop-my_app"));
    await user.click(screen.getByText("Cancel"));

    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(stopApp).not.toHaveBeenCalled();
  });

  // -- Instance-level routing --

  const instance = "office";

  it("calls startInstance (not startApp) when instance prop is provided", async () => {
    const user = userEvent.setup();
    startInstance.mockResolvedValue({ app_key: "my_app", action: "start", instance_name: "office", outcomes: [] });

    const { getByTestId } = render(<Buttons status="stopped" instance={instance} />);

    await user.click(getByTestId("btn-start-my_app-office"));

    expect(startInstance).toHaveBeenCalledWith("my_app", "office");
    expect(startApp).not.toHaveBeenCalled();
  });

  it("calls stopInstance (not stopApp) when instance prop is provided", async () => {
    const user = userEvent.setup();
    stopInstance.mockResolvedValue({ app_key: "my_app", action: "stop", instance_name: "office", outcomes: [] });

    const { getByTestId } = render(<Buttons status="running" instance={instance} />);

    await user.click(getByTestId("btn-stop-my_app-office"));

    await user.click(screen.getByTestId("confirm-btn-danger"));

    expect(stopInstance).toHaveBeenCalledWith("my_app", "office");
    expect(stopApp).not.toHaveBeenCalled();
  });

  it("calls reloadInstance (not reloadApp) when instance prop is provided", async () => {
    const user = userEvent.setup();
    reloadInstance.mockResolvedValue({ app_key: "my_app", action: "reload", instance_name: "office", outcomes: [] });

    const { getByTestId } = render(<Buttons status="running" instance={instance} />);

    await user.click(getByTestId("btn-reload-my_app-office"));

    expect(reloadInstance).toHaveBeenCalledWith("my_app", "office");
    expect(reloadApp).not.toHaveBeenCalled();
  });

  it("shows only Stop for a running instance no longer in the config", () => {
    const { getByTestId, queryByTestId } = render(<Buttons status="running" instance={instance} instanceOrphaned />);
    expect(getByTestId("btn-stop-my_app-office")).toBeDefined();
    expect(queryByTestId("btn-reload-my_app-office")).toBeNull();
    expect(queryByTestId("btn-start-my_app-office")).toBeNull();
  });

  it("shows no Start for a failed instance no longer in the config", () => {
    const { queryByTestId } = render(<Buttons status="failed" instance={instance} instanceOrphaned />);
    expect(queryByTestId("btn-start-my_app-office")).toBeNull();
  });

  it("ignores instanceOrphaned for app-level buttons", () => {
    const { getByTestId } = render(<Buttons status="running" instanceOrphaned />);
    expect(getByTestId("btn-reload-my_app")).toBeDefined();
  });

  it("uses instance-aware testid and aria-label when instance prop is provided", () => {
    const { getByTestId } = render(<Buttons status="stopped" instance={instance} />);

    const btn = getByTestId("btn-start-my_app-office");
    expect(btn).toBeDefined();
    expect(btn.getAttribute("aria-label")).toBe("Start instance 'office'");
  });

  it("uses instance-aware toast text when instance prop is provided", async () => {
    const user = userEvent.setup();
    reloadInstance.mockResolvedValue({ app_key: "my_app", action: "reload", instance_name: "office", outcomes: [] });

    const { getByTestId } = render(<Buttons status="running" instance={instance} />);

    await user.click(getByTestId("btn-reload-my_app-office"));

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith("Instance 'office' of 'my_app' reloaded");
    });
  });

  it("shows instance-aware error toast when instance prop is provided and action fails", async () => {
    const user = userEvent.setup();
    startInstance.mockRejectedValue(new Error("Connection refused"));

    const { getByTestId } = render(<Buttons status="stopped" instance={instance} />);

    await user.click(getByTestId("btn-start-my_app-office"));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to start instance 'office' of 'my_app': Connection refused");
    });
  });

  it("warns when the server-confirmed instance_name disagrees with the requested one", async () => {
    const user = userEvent.setup();
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    startInstance.mockResolvedValue({ app_key: "my_app", action: "start", instance_name: "warehouse", outcomes: [] });

    const { getByTestId } = render(<Buttons status="stopped" instance={instance} />);

    await user.click(getByTestId("btn-start-my_app-office"));

    await waitFor(() => {
      expect(warnSpy).toHaveBeenCalledWith(
        "Requested instance 'office' of 'my_app' but server confirmed instance 'warehouse'",
      );
    });

    warnSpy.mockRestore();
  });

  it("does not warn when the server-confirmed instance_name matches the requested one", async () => {
    const user = userEvent.setup();
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    startInstance.mockResolvedValue({ app_key: "my_app", action: "start", instance_name: "office", outcomes: [] });

    const { getByTestId } = render(<Buttons status="stopped" instance={instance} />);

    await user.click(getByTestId("btn-start-my_app-office"));

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalled();
    });
    expect(warnSpy).not.toHaveBeenCalled();

    warnSpy.mockRestore();
  });

  it("shows instance name in stop confirm dialog title and description when instance prop is provided", async () => {
    const user = userEvent.setup();
    render(<Buttons status="running" instance={instance} />);

    await user.click(screen.getByTestId("btn-stop-my_app-office"));

    expect(screen.getByText("Stop instance 'office'?")).toBeDefined();
    expect(
      screen.getByText("Stop instance 'office' of 'my_app'? It will stop processing events until restarted."),
    ).toBeDefined();
    expect(stopInstance).not.toHaveBeenCalled();
  });

  it("calls stopInstance when the confirm dialog's Stop action is confirmed with instance prop", async () => {
    const user = userEvent.setup();
    stopInstance.mockResolvedValue({ app_key: "my_app", action: "stop", instance_name: "office", outcomes: [] });

    render(<Buttons status="running" instance={instance} />);

    await user.click(screen.getByTestId("btn-stop-my_app-office"));
    await user.click(screen.getByTestId("confirm-btn-danger"));

    expect(stopInstance).toHaveBeenCalledWith("my_app", "office");
  });
});

describe("ActionButtons filled button", () => {
  const filled = (labels: ("start" | "stop" | "reload")[]) => {
    const { getAllByRole } = render(
      <ActionButtons
        appKey="my_app"
        actions={labels.map((action) => ({ action, label: action, ariaLabel: action }))}
      />,
    );
    return getAllByRole("button")
      .filter((button) => button.className.includes("bg-[var(--look-button)]"))
      .map((button) => button.textContent);
  };

  it("fills Start and leaves Reload plain when both show", () => {
    expect(filled(["start", "reload", "stop"])).toEqual(["start"]);
  });

  it("fills Reload when there's nothing to start", () => {
    expect(filled(["reload", "stop"])).toEqual(["reload"]);
  });
});
