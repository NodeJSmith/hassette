import { act } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAppStore } from "../state/store";
import { createConnectedData, restartEpochFor } from "../test/factories";
import { advanceTime, useFakeTimersForEachTest, waitForCallCount } from "../test/query-test-utils";
import { expectFetchSince, renderAndWaitForFirstFetch, renderScopedQuery } from "../test/scoped-query-test-utils";

const BASE_TIMESTAMP_SECONDS = 1_700_000_000;
const TWO_HOURS_MS = 7_200_000;

describe("useScopedQuery", () => {
  useFakeTimersForEachTest();

  beforeEach(() => {
    vi.setSystemTime(BASE_TIMESTAMP_SECONDS * 1000);
  });

  it("blocks fetches until restartEpochSeconds is available for since-restart preset", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    const { result } = renderScopedQuery("test-key", fetcher, { storeOverrides: { timePreset: "since-restart" } });

    // Advance time — should still not fetch
    act(() => {
      vi.advanceTimersByTime(100);
    });

    expect(fetcher).toHaveBeenCalledTimes(0);
    expect(result.current.isPending).toBe(true);
  });

  it("fetches once restartEpochSeconds becomes available", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    renderScopedQuery("test-fetch-on-epoch", fetcher, { storeOverrides: { timePreset: "since-restart" } });

    // Still blocked
    expect(fetcher).toHaveBeenCalledTimes(0);

    // restartEpochSeconds arrives
    act(() => {
      useAppStore.setState({ restartEpochSeconds: restartEpochFor(120) });
    });

    await waitForCallCount(fetcher, 1);
  });

  it("uses the restart epoch as since for the since-restart preset", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    renderScopedQuery("test-since-restart", fetcher, { storeOverrides: { timePreset: "since-restart" } });

    const expectedSince = BASE_TIMESTAMP_SECONDS - 300;
    act(() => {
      useAppStore.setState({ restartEpochSeconds: restartEpochFor(300) });
    });

    await waitForCallCount(fetcher, 1);

    expect(fetcher).toHaveBeenCalledWith(expectedSince, expect.any(AbortSignal));
  });

  it("keeps the same since-restart since on refetches made long after the connect", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");
    const { result } = renderScopedQuery("test-no-drift", fetcher, { storeOverrides: { timePreset: "since-restart" } });

    act(() => {
      useAppStore.getState().handleWsConnected(createConnectedData({ uptime_seconds: 300 }), false);
    });
    await waitForCallCount(fetcher, 1);

    advanceTime(TWO_HOURS_MS);
    await act(async () => {
      await result.current.refetch();
    });

    const restart = BASE_TIMESTAMP_SECONDS - 300;
    expect(fetcher.mock.calls.map(([since]) => since)).toEqual([restart, restart]);
  });

  it("computes since = now - 3600 for 1h preset", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    renderScopedQuery("test-1h", fetcher, {
      storeOverrides: { timePreset: "1h", restartEpochSeconds: restartEpochFor(7200) },
    });

    await expectFetchSince(fetcher, BASE_TIMESTAMP_SECONDS - 3600);
  });

  it("computes since = now - 86400 for 24h preset", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    renderScopedQuery("test-24h", fetcher, { storeOverrides: { timePreset: "24h", restartEpochSeconds: null } });

    await expectFetchSince(fetcher, BASE_TIMESTAMP_SECONDS - 86400);
  });

  it("computes since = now - 604800 for 7d preset", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    renderScopedQuery("test-7d", fetcher, { storeOverrides: { timePreset: "7d", restartEpochSeconds: null } });

    await expectFetchSince(fetcher, BASE_TIMESTAMP_SECONDS - 604800);
  });

  it("respects effectiveTimePreset — urlWindowParam overrides timePreset", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    renderScopedQuery("test-url-override", fetcher, {
      storeOverrides: { timePreset: "1h", urlWindowParam: "7d", restartEpochSeconds: restartEpochFor(7200) },
    });

    // Should use 7d (urlWindowParam), not 1h (timePreset)
    await expectFetchSince(fetcher, BASE_TIMESTAMP_SECONDS - 604800);
  });

  it("refetches when preset changes (different query key)", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    await renderAndWaitForFirstFetch("test-preset-change", fetcher, {
      storeOverrides: { timePreset: "1h", restartEpochSeconds: restartEpochFor(7200) },
    });

    act(() => {
      useAppStore.setState({ timePreset: "24h" });
    });

    await waitForCallCount(fetcher, 2);

    // Second call should use 24h window; use toBeCloseTo for floating-point tolerance
    const lastCallArg = fetcher.mock.calls[1][0] as number;
    expect(lastCallArg).toBeCloseTo(BASE_TIMESTAMP_SECONDS - 86400, 0);
  });

  it("refetches when restartEpochSeconds changes for since-restart preset (epoch is in key)", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    await renderAndWaitForFirstFetch("test-epoch-in-key", fetcher, {
      storeOverrides: { timePreset: "since-restart", restartEpochSeconds: restartEpochFor(300) },
    });

    act(() => {
      useAppStore.setState({ restartEpochSeconds: restartEpochFor(5) });
    });

    await waitForCallCount(fetcher, 2);

    // since = now - 5; use toBeCloseTo for floating-point tolerance
    const lastCallArg = fetcher.mock.calls[1][0] as number;
    expect(lastCallArg).toBeCloseTo(BASE_TIMESTAMP_SECONDS - 5, 0);
  });

  it("does NOT refetch when restartEpochSeconds changes for fixed-window presets (epoch not in key)", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    await renderAndWaitForFirstFetch("test-epoch-not-in-key", fetcher, {
      storeOverrides: { timePreset: "1h", restartEpochSeconds: restartEpochFor(100) },
    });

    // restartEpochSeconds changes — should NOT cause a refetch for fixed-window preset
    act(() => {
      useAppStore.setState({ restartEpochSeconds: restartEpochFor(9999) });
    });
    act(() => {
      vi.advanceTimersByTime(100);
    });

    // Still just the one fetch
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("fetches immediately with since=null (all-time) when waitForRestartEpoch is false and the epoch is unavailable", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");
    // restartEpochSeconds defaults to null

    const { result } = renderScopedQuery("test-no-wait", fetcher, {
      storeOverrides: { timePreset: "since-restart" },
      hookOptions: { waitForRestartEpoch: false },
    });

    await waitForCallCount(fetcher, 1);

    expect(fetcher).toHaveBeenCalledWith(null, expect.any(AbortSignal));

    await vi.waitFor(() => {
      expect(result.current.isPending).toBe(false);
    });
  });

  it("refetches with the accurate window once the epoch arrives when waitForRestartEpoch is false", async () => {
    const fetcher = vi.fn<(since: number | null, signal: AbortSignal) => Promise<string>>().mockResolvedValue("data");

    await renderAndWaitForFirstFetch("test-no-wait-refetch", fetcher, {
      storeOverrides: { timePreset: "since-restart" },
      hookOptions: { waitForRestartEpoch: false },
    });
    expect(fetcher).toHaveBeenCalledWith(null, expect.any(AbortSignal));

    act(() => {
      useAppStore.setState({ restartEpochSeconds: restartEpochFor(300) });
    });

    await waitForCallCount(fetcher, 2);

    const lastCallArg = fetcher.mock.calls[1][0];
    expect(lastCallArg).toBeCloseTo(BASE_TIMESTAMP_SECONDS - 300, 0);
  });

  it("does not refetch when timePreset changes while urlWindowParam is overriding", async () => {
    const fetcher = vi.fn().mockResolvedValue("data");

    await renderAndWaitForFirstFetch("test-no-refetch-when-overriding", fetcher, {
      storeOverrides: { timePreset: "1h", urlWindowParam: "7d", restartEpochSeconds: restartEpochFor(7200) },
    });

    // Changing timePreset while urlWindowParam is active should not refetch
    // because effectiveTimePreset (urlWindowParam = "7d") hasn't changed
    act(() => {
      useAppStore.setState({ timePreset: "24h" });
    });
    act(() => {
      vi.advanceTimersByTime(100);
    });

    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
