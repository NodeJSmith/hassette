import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { createAppRun, createExecution } from "../test/factories";
import { createTestQueryClient } from "../test/query-test-utils";
import { server } from "../test/server";
import type { RunEntry, ShownRun } from "./app-detail-activity-model";
import { FailureRepeats, QuickRepeats } from "./app-detail-repeats";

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

/** Keeps what's shown, as Activity does for an open row. */
function Failures({ latest, opened }: { latest: RunEntry; opened: ShownRun | null }) {
  const [shown, onShow] = useState(opened);
  return (
    <FailureRepeats latest={latest} shown={shown} onShow={onShow} nowMs={NOW * 1000}>
      {(entry) => <p data-testid="shown">{entry.run.execution.execution_id}</p>}
    </FailureRepeats>
  );
}

/** Renders the stepper for the latest failure it's given, always with the same query client. */
function failureRepeats(opened: ShownRun | null) {
  const client = createTestQueryClient();
  return (latest: RunEntry) => (
    <QueryClientProvider client={client}>
      <Failures latest={latest} opened={opened} />
    </QueryClientProvider>
  );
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
  render(failureRepeats(null)(failure("latest", 60)));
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
  const repeats = failureRepeats(null);
  const { rerender } = render(repeats(failure("latest", 60)));
  await userEvent.click(screen.getByRole("button", { name: "First" }));
  await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 60"));

  count = 61;
  rerender(repeats(failure("newer", 1)));

  await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 61"));
});

describe("the run a row opened on", () => {
  const first = failure("first-seen", 60);
  const position = () => screen.getByTestId("repeat-position").textContent;
  const shown = () => screen.getByTestId("shown").textContent;

  it("stays the one shown as the failure repeats, and the count grows", async () => {
    server.use(
      http.get("/api/executions/:execution_id/repeats", () => HttpResponse.json({ entry: first, nth: 60, count: 61 })),
    );
    const repeats = failureRepeats({ from: "first-seen", entry: first, nth: 60, since: null });
    const { rerender } = render(repeats(first));
    expect(position()).toContain("Failure 60 of 60");

    const newer = failure("newer", 1);
    rerender(repeats({ ...newer, repeats: { count: 61, first_ts: NOW - 3600 } }));

    await waitFor(() => expect(position()).toContain("Failure 60 of 61"));
    expect(shown()).toBe("first-seen");
    await userEvent.click(screen.getByRole("button", { name: "Latest" }));
    expect(position()).toContain("Failure 61 of 61");
    expect(shown()).toBe("newer");

    // Latest follows new ones again.
    rerender(repeats({ ...failure("newest", 0), repeats: { count: 62, first_ts: NOW - 3600 } }));
    expect(shown()).toBe("newest");
  });

  it("stays readable when the new count can't be loaded", async () => {
    let asked = 0;
    server.use(
      http.get("/api/executions/:execution_id/repeats", () => {
        asked += 1;
        return HttpResponse.json({ detail: "database is locked" }, { status: 503 });
      }),
    );
    const repeats = failureRepeats({ from: "first-seen", entry: first, nth: 60, since: null });
    const { rerender } = render(repeats(first));
    rerender(repeats({ ...failure("newer", 1), repeats: { count: 61, first_ts: NOW - 3600 } }));

    await waitFor(() => expect(asked).toBeGreaterThan(0));
    expect(shown()).toBe("first-seen");
    expect(position()).toContain("Failure 60 of 61");
  });

  it("stays the one shown as quick repeats arrive", async () => {
    const quick = (id: string, ago: number) => ({ ...failure(id, ago), repeats: undefined });
    const opened = quick("opened", 5);
    function Quick({ runs }: { runs: RunEntry[] }) {
      const [shown, onShow] = useState<ShownRun | null>({ from: "opened", entry: opened, nth: 1, since: null });
      return (
        <QuickRepeats runs={runs} shown={shown} onShow={onShow} nowMs={NOW * 1000}>
          {(entry) => <p data-testid="shown">{entry.run.execution.execution_id}</p>}
        </QuickRepeats>
      );
    }
    const repeats = (runs: RunEntry[]) => <Quick runs={runs} />;
    const { rerender } = render(repeats([opened]));
    expect(screen.queryByTestId("repeat-position")).toBeNull();

    rerender(repeats([quick("newer", 1), opened]));

    expect(position()).toContain("Failure 1 of 2");
    expect(shown()).toBe("opened");
    await userEvent.click(screen.getByRole("button", { name: "Latest" }));
    expect(shown()).toBe("newer");
  });

  it("stays the one shown when its number isn't known, as after a search", async () => {
    const repeats = failureRepeats({ from: "first-seen", entry: first, nth: null, since: null });
    render(repeats({ ...failure("newer", 1), repeats: { count: 61, first_ts: NOW - 3600 } }));

    expect(shown()).toBe("first-seen");
    expect(position()).toContain("Failure, one of 61");
    expect(screen.getByRole("button", { name: "Previous" }).getAttribute("aria-disabled")).toBe("true");
    await userEvent.click(screen.getByRole("button", { name: "Latest" }));
    expect(shown()).toBe("newer");
  });

  it("stays until the one stepped to loads", async () => {
    server.use(http.get("/api/executions/:execution_id/repeats", () => delay("infinite")));
    const repeats = failureRepeats({ from: "first-seen", entry: first, nth: 60, since: null });
    render(repeats({ ...failure("newer", 1), repeats: { count: 61, first_ts: NOW - 3600 } }));

    await userEvent.click(screen.getByRole("button", { name: "Previous" }));

    expect(shown()).toBe("first-seen");
  });

  it("gives way to the latest, not an earlier step, while another loads", async () => {
    server.use(
      http.get("/api/executions/:execution_id/repeats", async ({ request }) => {
        const nth = Number(new URL(request.url).searchParams.get("nth"));
        if (nth === 59) return HttpResponse.json({ entry: failure("older", 90), nth, count: 60 });
        return delay("infinite");
      }),
    );
    render(failureRepeats(null)(failure("latest", 60)));
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(shown()).toBe("older"));
    await userEvent.click(screen.getByRole("button", { name: "Latest" }));

    await userEvent.click(screen.getByRole("button", { name: "First" }));

    expect(shown()).toBe("latest");
  });

  it("keeps the number it had as the latest once it no longer is", async () => {
    const repeats = failureRepeats({ from: "first-seen", entry: first, nth: null, since: null });
    const { rerender } = render(repeats(first));
    expect(position()).toContain("Failure 60 of 60");

    rerender(repeats({ ...failure("newer", 1), repeats: { count: 61, first_ts: NOW - 3600 } }));

    expect(position()).toContain("Failure 60 of 61");
  });
});
