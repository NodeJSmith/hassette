import { describe, expect, it } from "vitest";

import { nameList, pluralize } from "./format";

describe("pluralize", () => {
  it("count=1 uses singular form", () => {
    expect(pluralize(1, "entry", "entries")).toBe("1 entry");
    expect(pluralize(1, "job")).toBe("1 job");
  });

  it("count != 1 appends 's' when no plural given", () => {
    expect(pluralize(0, "job")).toBe("0 jobs");
    expect(pluralize(2, "job")).toBe("2 jobs");
    expect(pluralize(10, "listener")).toBe("10 listeners");
  });

  it("count != 1 uses custom plural form", () => {
    expect(pluralize(0, "entry", "entries")).toBe("0 entries");
    expect(pluralize(2, "entry", "entries")).toBe("2 entries");
  });

  it("count=0 uses plural (default 's')", () => {
    expect(pluralize(0, "item")).toBe("0 items");
  });
});

describe("nameList", () => {
  it("joins names as a sentence would", () => {
    expect([nameList(["a"]), nameList(["a", "b"]), nameList(["a", "b", "c"])]).toEqual(["a", "a and b", "a, b and c"]);
  });
});
