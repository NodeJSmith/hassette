import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { createAppSummary, createInstance } from "@/test/factories";
import { server } from "@/test/server";

import { jumpGroups, type JumpSources } from "./jump-items";

const LIVE = { apps: {}, instances: {} };

function actions(manifests: JumpSources["manifests"]) {
  const groups = jumpGroups({
    query: "",
    manifests,
    appStatuses: LIVE,
    listeners: [],
    jobs: [],
    devices: [],
    range: "in the last 24 hours",
    navigate: vi.fn(),
  });
  return groups.find((group) => group.heading === "Actions")?.items ?? [];
}

const item = (manifests: JumpSources["manifests"], id: string) => actions(manifests).find((a) => a.id === id)!;

const failed = createAppSummary({ app_key: "porch_lights", status: "failed" });
const degraded = createAppSummary({
  app_key: "climate",
  status: "degraded",
  instance_count: 2,
  instances: [
    createInstance({ app_key: "climate", instance_name: "kitchen", status: "failed" }),
    createInstance({ app_key: "climate", instance_name: "office", status: "running" }),
  ],
});

describe("Jump to actions", () => {
  it("asks before reloading every app", () => {
    expect(item([], "action-reload-all").confirm?.title).toBe("Reload every app?");
  });

  it("names what stopping the failing apps will stop", () => {
    expect(item([failed, degraded], "action-stop-failing").confirm).toMatchObject({
      body: "Stops porch_lights and kitchen of climate. The other instances keep running.",
      destructive: true,
    });
  });

  it("says nothing about other instances when only whole apps stop", () => {
    expect(item([failed], "action-stop-failing").confirm?.body).toBe("Stops porch_lights.");
  });

  it("stops a failed app whole, and only the failed instances of a degraded one", async () => {
    const stopped: string[] = [];
    server.use(
      http.post("/api/apps/:app_key/stop", ({ params }) => {
        stopped.push(String(params.app_key));
        return HttpResponse.json({});
      }),
      http.post("/api/apps/:app_key/instances/:instance/stop", ({ params }) => {
        stopped.push(`${String(params.app_key)}/${String(params.instance)}`);
        return HttpResponse.json({});
      }),
    );

    item([failed, degraded], "action-stop-failing").run();

    await vi.waitFor(() => expect(stopped.sort()).toEqual(["climate/kitchen", "porch_lights"]));
  });

  it("has nothing to ask when no app is failing", () => {
    expect(item([createAppSummary()], "action-stop-failing").confirm).toBeUndefined();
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
      devices: [],
      range: "",
      navigate: vi.fn(),
    });
    expect(groups[0].items[0].what).toBe("Instance of Test App, Not started");
  });
});
