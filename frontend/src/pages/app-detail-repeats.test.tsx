import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { createAppRun, createExecution } from "../test/factories";
import { createTestQueryClient } from "../test/query-test-utils";
import { server } from "../test/server";
import type { RunEntry } from "./app-detail-activity-model";
import { FailureRepeats } from "./app-detail-repeats";

const NOW = Date.now() / 1000;

function failure(id: string, ago: number): RunEntry {
  const execution = createExecution("handler", {
    execution_id: id,
    execution_start_ts: NOW - ago,
    status: "error",
    error_message: "Boom",
  });
  return {
    type: "run",
    ts: NOW - ago,
    app_key: "test_app",
    instance_name: "inst_0",
    run: createAppRun({ execution }),
    repeats: { count: 60, first_ts: NOW - 3600 },
  };
}

it("steps on from the run it was given when there aren't as many as asked for any more", async () => {
  const asked: number[] = [];
  server.use(
    http.get("/api/executions/:execution_id/repeats", ({ request }) => {
      const nth = Math.min(Number(new URL(request.url).searchParams.get("nth")), 57);
      asked.push(nth);
      return HttpResponse.json({ entry: failure(`run-${nth}`, 60), nth, count: 57 });
    }),
  );
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <FailureRepeats latest={failure("latest", 60)} nowMs={NOW * 1000}>
        {() => null}
      </FailureRepeats>
    </QueryClientProvider>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 57 of 57"));

  await userEvent.click(screen.getByRole("button", { name: "Previous" }));

  await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 56 of 57"));
  expect(asked).toEqual([57, 56]);
});

it("counts a new failure even when an old one leaves the time range as it arrives", async () => {
  let count = 60;
  server.use(
    http.get("/api/executions/:execution_id/repeats", () =>
      HttpResponse.json({ entry: failure("first", 3600), nth: 1, count }),
    ),
  );
  const client = createTestQueryClient();
  const repeats = (latest: RunEntry) => (
    <QueryClientProvider client={client}>
      <FailureRepeats latest={latest} nowMs={NOW * 1000}>
        {() => null}
      </FailureRepeats>
    </QueryClientProvider>
  );
  const { rerender } = render(repeats(failure("latest", 60)));
  await userEvent.click(screen.getByRole("button", { name: "First" }));
  await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 60"));

  count = 61;
  rerender(repeats(failure("newer", 1)));

  await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 61"));
});
