import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PRESET_WINDOW_SECONDS, resolveSince } from "./time-window";

const BASE_TIMESTAMP_SECONDS = 1_700_000_000; // arbitrary fixed epoch in seconds

describe("PRESET_WINDOW_SECONDS", () => {
  it("has correct value for 1h", () => {
    expect(PRESET_WINDOW_SECONDS["1h"]).toBe(3600);
  });

  it("has correct value for 24h", () => {
    expect(PRESET_WINDOW_SECONDS["24h"]).toBe(86400);
  });

  it("has correct value for 7d", () => {
    expect(PRESET_WINDOW_SECONDS["7d"]).toBe(604800);
  });
});

describe("resolveSince", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(BASE_TIMESTAMP_SECONDS * 1000);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("returns the restart epoch for since-restart, however much later it's called", () => {
    const restartEpochSeconds = BASE_TIMESTAMP_SECONDS - 300;
    expect(resolveSince("since-restart", restartEpochSeconds)).toBe(restartEpochSeconds);
    vi.setSystemTime((BASE_TIMESTAMP_SECONDS + 7200) * 1000);
    expect(resolveSince("since-restart", restartEpochSeconds)).toBe(restartEpochSeconds);
  });

  it("returns undefined for since-restart when restartEpochSeconds is null", () => {
    const result = resolveSince("since-restart", null);
    expect(result).toBeUndefined();
  });

  it("returns Date.now()/1000 - 3600 for 1h preset", () => {
    const result = resolveSince("1h", null);
    expect(result).toBe(BASE_TIMESTAMP_SECONDS - 3600);
  });

  it("returns Date.now()/1000 - 86400 for 24h preset", () => {
    const result = resolveSince("24h", null);
    expect(result).toBe(BASE_TIMESTAMP_SECONDS - 86400);
  });

  it("returns Date.now()/1000 - 604800 for 7d preset", () => {
    const result = resolveSince("7d", null);
    expect(result).toBe(BASE_TIMESTAMP_SECONDS - 604800);
  });

  it("returns a valid number for 1h even when a restart epoch is provided", () => {
    // Fixed-window presets ignore the restart epoch
    const result = resolveSince("1h", BASE_TIMESTAMP_SECONDS - 7200);
    expect(result).toBe(BASE_TIMESTAMP_SECONDS - 3600);
  });
});
