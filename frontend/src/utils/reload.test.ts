import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { ReloadResponse } from "@/api/endpoints";

import { reloadAllWithToast, reloadChangedWithToast, reloadSummary } from "./reload";

vi.mock(import("@/api/endpoints"), async (importOriginal) => ({
  ...(await importOriginal()),
  reloadAllApps: vi.fn(),
  reloadChangedApps: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { reloadAllApps, reloadChangedApps } = vi.mocked(await import("@/api/endpoints"));
const { toast } = await import("sonner");

type AppResult = ReloadResponse["apps"][number];

const LIGHTS: AppResult = { app_key: "lights", action: "reload", result: "succeeded", outcomes: [] };
const DOOR: AppResult = {
  app_key: "door",
  action: "reload",
  result: "failed",
  outcomes: [
    {
      instance_name: "front",
      result: "failed",
      needs_restart: false,
      reason: "no module named notify",
      left_stopped: false,
      unchanged: false,
    },
    {
      instance_name: "back",
      result: "failed",
      needs_restart: false,
      reason: "no module named notify",
      left_stopped: false,
      unchanged: false,
    },
  ],
};
const OLD: AppResult = { app_key: "old", action: "stop", result: "succeeded", outcomes: [] };
const NEW: AppResult = { app_key: "new", action: "start", result: "succeeded", outcomes: [] };

function response(...apps: AppResult[]): ReloadResponse {
  const count = (result: string) => apps.filter((app) => app.result === result).length;
  return { apps, counts: { succeeded: count("succeeded"), failed: count("failed"), refused: count("refused") } };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("reloadSummary", () => {
  it("says which settings wait for a restart when no app was touched", () => {
    const waiting = (...keys: string[]) => ({ ...response(), settings_needing_restart: keys });
    expect(reloadSummary(waiting("web_api.port"), "Nothing")).toBe("web_api.port needs a Hassette restart");
    expect(reloadSummary(waiting("a", "b"), "Nothing")).toBe("a, b need a Hassette restart");
    expect(reloadSummary(waiting("a", "b", "c", "d"), "Nothing")).toBe("4 settings need a Hassette restart");
  });

  it("counts apps by what happened to them", () => {
    expect(reloadSummary(response(DOOR, LIGHTS, NEW, OLD), "Nothing")).toBe(
      "1 app failed, 1 app reloaded, 1 app started, 1 app stopped",
    );
  });

  it("says when there was nothing to reload", () => {
    expect(reloadSummary(response(), "Nothing")).toBe("Nothing");
  });
});

describe("reloadAllWithToast", () => {
  it("shows success when every app came back", async () => {
    reloadAllApps.mockResolvedValue(response(LIGHTS));
    await reloadAllWithToast();
    expect(toast.success).toHaveBeenCalledWith("1 app reloaded");
  });

  it("names each app that failed, with its reason once", async () => {
    reloadAllApps.mockResolvedValue(response(DOOR, LIGHTS));
    await reloadAllWithToast();
    expect(toast.error).toHaveBeenCalledWith("1 app failed, 1 app reloaded", {
      description: "door failed: no module named notify",
    });
  });

  it("says nothing was reloaded when the session has expired", async () => {
    reloadAllApps.mockRejectedValue(new ApiError(401, "Unauthorized", "Sign in again"));
    await reloadAllWithToast();
    expect(toast.error).toHaveBeenCalledWith("No apps were reloaded. Sign in again");
  });

  it("says nothing was reloaded when the config is invalid", async () => {
    reloadAllApps.mockRejectedValue(
      new ApiError(409, "Conflict", "The configuration is invalid", "reload_config_invalid"),
    );
    await reloadAllWithToast();
    expect(toast.error).toHaveBeenCalledWith("No apps were reloaded. The configuration is invalid");
  });

  it.each([new ApiError(504, "Gateway Timeout"), new TypeError("Failed to fetch")])(
    "says the reload may still be running after %s",
    async (error) => {
      reloadAllApps.mockRejectedValue(error);
      await reloadAllWithToast();
      expect(toast.error).toHaveBeenCalledWith(`Reload all may still be running: ${error.message}`);
    },
  );
});

describe("reloadChangedWithToast", () => {
  it("says when no app was affected", async () => {
    reloadChangedApps.mockResolvedValue(response());
    await reloadChangedWithToast();
    expect(reloadAllApps).not.toHaveBeenCalled();
    expect(toast.success).toHaveBeenCalledWith("No app needed to restart");
  });

  it("names itself when the connection drops", async () => {
    reloadChangedApps.mockRejectedValue(new TypeError("Failed to fetch"));
    await reloadChangedWithToast();
    expect(toast.error).toHaveBeenCalledWith("Reload changed may still be running: Failed to fetch");
  });
});

it("adds the settings that wait for a restart under what happened to the apps", async () => {
  reloadChangedApps.mockResolvedValue({ ...response(LIGHTS), settings_needing_restart: ["web_api.port"] });

  await reloadChangedWithToast();

  expect(toast.success).toHaveBeenCalledWith("1 app reloaded", {
    description: "web_api.port needs a Hassette restart",
  });
});
