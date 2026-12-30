import { describe, expect, it } from "vitest";

import { isFailureStatus, isReloadableStatus } from "./status";

describe("isFailureStatus", () => {
  it("treats failed, degraded, and crashed as failures", () => {
    expect(isFailureStatus("failed")).toBe(true);
    expect(isFailureStatus("degraded")).toBe(true);
    expect(isFailureStatus("crashed")).toBe(true);
  });

  it("treats non-failure statuses as not failures", () => {
    expect(isFailureStatus("running")).toBe(false);
    expect(isFailureStatus("stopped")).toBe(false);
    expect(isFailureStatus("disabled")).toBe(false);
    expect(isFailureStatus("blocked")).toBe(false);
  });

  it("returns false for an unrecognized status", () => {
    // @ts-expect-error — validates that isFailureStatus still rejects arbitrary strings.
    expect(isFailureStatus("exploding")).toBe(false);
  });
});

describe("isReloadableStatus", () => {
  it("treats running and degraded as reloadable", () => {
    expect(isReloadableStatus("running")).toBe(true);
    expect(isReloadableStatus("degraded")).toBe(true);
  });

  it("treats other statuses as not reloadable", () => {
    expect(isReloadableStatus("stopped")).toBe(false);
    expect(isReloadableStatus("failed")).toBe(false);
    expect(isReloadableStatus("disabled")).toBe(false);
  });
});
