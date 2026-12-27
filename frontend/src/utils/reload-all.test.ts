import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { ReloadAllResponse } from "@/api/endpoints";

import { reloadAllSummary, reloadAllWithToast } from "./reload-all";

vi.mock(import("@/api/endpoints"), async (importOriginal) => ({ ...(await importOriginal()), reloadAllApps: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { reloadAllApps } = vi.mocked(await import("@/api/endpoints"));
const { toast } = await import("sonner");

type AppResult = ReloadAllResponse["apps"][number];

const LIGHTS: AppResult = { app_key: "lights", action: "reload", result: "succeeded", outcomes: [] };
const DOOR: AppResult = {
  app_key: "door",
  action: "reload",
  result: "failed",
  outcomes: [
    { instance_name: "front", result: "failed", needs_restart: false, reason: "no module named notify" },
    { instance_name: "back", result: "failed", needs_restart: false, reason: "no module named notify" },
  ],
};
const OLD: AppResult = { app_key: "old", action: "stop", result: "succeeded", outcomes: [] };
const NEW: AppResult = { app_key: "new", action: "start", result: "succeeded", outcomes: [] };

function response(...apps: AppResult[]): ReloadAllResponse {
  const count = (result: string) => apps.filter((app) => app.result === result).length;
  return { apps, counts: { succeeded: count("succeeded"), failed: count("failed"), refused: count("refused") } };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("reloadAllSummary", () => {
  it("counts apps by what happened to them", () => {
    expect(reloadAllSummary(response(DOOR, LIGHTS, NEW, OLD))).toBe(
      "1 app failed, 1 app reloaded, 1 app started, 1 app stopped",
    );
  });

  it("says when there was nothing to reload", () => {
    expect(reloadAllSummary(response())).toBe("No apps to reload");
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
