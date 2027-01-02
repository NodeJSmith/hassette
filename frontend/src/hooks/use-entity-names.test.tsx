import { QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createTestQueryClient } from "../test/query-test-utils";
import { server } from "../test/server";
import { ENTITY_NAMES_RETRY_MS, useEntityNames } from "./use-entity-names";

describe("useEntityNames", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks again while the server has no names yet", async () => {
    let calls = 0;
    server.use(
      http.get("/api/entities/names", () => {
        calls++;
        return HttpResponse.json({ names: calls === 1 ? {} : { "light.porch": "Porch light" } });
      }),
    );
    const client = createTestQueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useEntityNames(), { wrapper });
    await vi.waitFor(() => expect(calls).toBe(1));
    expect(result.current("light.porch")).toBe("light.porch");

    await vi.advanceTimersByTimeAsync(ENTITY_NAMES_RETRY_MS);
    await vi.waitFor(() => expect(result.current("light.porch")).toBe("Porch light"));
  });
});
