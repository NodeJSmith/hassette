import { describe, expect, it } from "vitest";

import { MASKED_SECRET, sameValue, valueText } from "./setting-value";

describe("valueText", () => {
  it("joins a plain list", () => {
    expect(valueText(["light.hall", "light.porch"])).toBe("light.hall, light.porch");
  });

  it("keeps the inner lists of a nested one apart", () => {
    expect(valueText([[1, 2], [3]])).toBe("[[1,2],[3]]");
    expect(valueText([["a", MASKED_SECRET]])).toBe('[["a","Set, hidden"]]');
  });
});

describe("sameValue", () => {
  it("never calls two hidden secrets the same, since they can't be compared", () => {
    expect(sameValue(MASKED_SECRET, MASKED_SECRET)).toBe(false);
  });
});
