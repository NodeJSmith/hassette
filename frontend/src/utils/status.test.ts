import { describe, expect, it } from "vitest";

import { isReloadableStatus } from "./status";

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
