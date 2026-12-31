import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { advanceTime, useFakeTimersForEachTest } from "../test/query-test-utils";
import { SEARCH_DEBOUNCE_MS, useDebounced } from "./use-debounced";

describe("useDebounced", () => {
  useFakeTimersForEachTest();

  it("settles once typing pauses, skipping what was typed on the way", () => {
    const { result, rerender } = renderHook(({ value }) => useDebounced(value), { initialProps: { value: "" } });

    for (const value of ["l", "li", "lig"]) {
      rerender({ value });
      advanceTime(SEARCH_DEBOUNCE_MS - 1);
      expect(result.current).toBe("");
    }
    advanceTime(1);

    expect(result.current).toBe("lig");
  });

  it("clears at once", () => {
    const { result, rerender } = renderHook(({ value }) => useDebounced(value), { initialProps: { value: "light" } });

    rerender({ value: "" });
    expect(result.current).toBe("");

    // Typing again doesn't bring back what was cleared.
    rerender({ value: "x" });
    expect(result.current).toBe("");
  });
});
