import { http, HttpResponse } from "msw";
import { toast } from "sonner";
import { describe, expect, it, vi } from "vitest";

import { createAppSummary, createInstance } from "@/test/factories";
import { server } from "@/test/server";

import { jumpGroups } from "./jump-items";

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), loading: vi.fn(), dismiss: vi.fn() },
}));

const LIVE = { apps: {}, instances: {} };

function action(id: string) {
  const groups = jumpGroups({
    query: "",
    manifests: [],
    appStatuses: LIVE,
    listeners: [],
    jobs: [],
    targets: [],
    range: "in the last 24 hours",
    navigate: vi.fn(),
  });
  return groups.flatMap((group) => group.items).find((item) => item.id === id)!;
}

describe("Jump to actions", () => {
  it("asks before reloading every app", () => {
    expect(action("action-reload-all").confirm?.title).toBe("Reload every app?");
  });

  it("says a reload is running until it ends", async () => {
    let finish = () => {};
    const finished = new Promise<void>((resolve) => (finish = resolve));
    server.use(
      http.post("/api/apps/reload", async () => {
        await finished;
        return HttpResponse.json({ apps: [] });
      }),
    );
    vi.mocked(toast.loading).mockReturnValue("waiting");

    action("action-reload-changed").run();
    expect(toast.loading).toHaveBeenCalledWith("Reloading…");
    expect(toast.dismiss).not.toHaveBeenCalled();

    finish();
    await vi.waitFor(() => expect(toast.dismiss).toHaveBeenCalledWith("waiting"));
  });

  it("names a status in words", () => {
    const groups = jumpGroups({
      query: "office",
      manifests: [
        createAppSummary({
          instance_count: 2,
          instances: [createInstance({ instance_name: "office", status: "not_started" })],
        }),
      ],
      appStatuses: LIVE,
      listeners: [],
      jobs: [],
      targets: [],
      range: "",
      navigate: vi.fn(),
    });
    expect(groups[0].items[0].what).toBe("Instance of Test App, Not started");
  });
});
