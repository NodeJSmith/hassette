import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { formatRelativeTime, nameList, pluralize } from "./format";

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

const BASE_TIMESTAMP_SECONDS = 1_700_000_000; // arbitrary fixed epoch in seconds

describe("formatRelativeTime", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(BASE_TIMESTAMP_SECONDS * 1000);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("diff < 60s returns 'just now'", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 0)).toBe("just now");
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 1)).toBe("just now");
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 59)).toBe("just now");
  });

  it("59s diff is still 'just now'", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 59)).toBe("just now");
  });

  it("exactly 60s diff switches to minutes", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 60)).toBe("1m ago");
  });

  it("minutes between 1 and 59", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 120)).toBe("2m ago");
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 3599)).toBe("59m ago");
  });

  it("3599s diff is still minutes", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 3599)).toBe("59m ago");
  });

  it("exactly 3600s diff switches to hours", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 3600)).toBe("1h ago");
  });

  it("hours between 1 and 23", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 10800)).toBe("3h ago");
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 86399)).toBe("23h ago");
  });

  it("86399s diff is still hours", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 86399)).toBe("23h ago");
  });

  it("exactly 86400s diff switches to days", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 86400)).toBe("1d ago");
  });

  it("multiple days", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS - 432000)).toBe("5d ago");
  });

  it("future timestamp <60s returns 'in <1m'", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS + 30)).toBe("in <1m");
  });

  it("future timestamp minutes", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS + 480)).toBe("in 8m");
  });

  it("future timestamp hours", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS + 7200)).toBe("in 2h");
  });

  it("future timestamp days", () => {
    expect(formatRelativeTime(BASE_TIMESTAMP_SECONDS + 172800)).toBe("in 2d");
  });
});

describe("nameList", () => {
  it("joins names as a sentence would", () => {
    expect([nameList(["a"]), nameList(["a", "b"]), nameList(["a", "b", "c"])]).toEqual(["a", "a and b", "a, b and c"]);
  });
});
