import { focusManager } from "@tanstack/react-query";
import { act, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { createQueryClient } from "@/lib/query-client";
import { queryKeys } from "@/lib/query-keys";
import { createSystemStatus } from "@/test/factories";
import { createTestQueryClient } from "@/test/query-test-utils";
import { renderWithAppState } from "@/test/render-helpers";
import { server } from "@/test/server";

import { UnreadEditsStrip, unreadText } from "./unread-edits-strip";

const SAVED = 1_800_000_000;
const edited = (...names: string[]) => names.map((name) => ({ file: `/apps/${name}`, saved_at: SAVED }));
const deleted = (...names: string[]) => names.map((name) => ({ file: `/apps/${name}`, saved_at: null }));

describe("unreadText", () => {
  it.each([
    [edited("motion.py"), "motion.py has edits that aren’t in use."],
    [edited("motion.py", "hassette.toml"), "motion.py and hassette.toml have edits that aren’t in use."],
    [edited("a.py", "b.py", "c.py", "d.py"), "a.py, b.py, c.py and 1 other file have edits that aren’t in use."],
    [
      edited("a.py", "b.py", "c.py", "d.py", "e.py"),
      "a.py, b.py, c.py and 2 other files have edits that aren’t in use.",
    ],
    [deleted("old.py"), "old.py was deleted but is still in use."],
    [
      [...edited("a.py"), ...deleted("old.py", "older.py")],
      "a.py has edits that aren’t in use. old.py and older.py were deleted but are still in use.",
    ],
  ])("names the files", (files, text) => {
    expect(unreadText(files)).toBe(text);
  });
});

describe("UnreadEditsStrip", () => {
  function show(status: Parameters<typeof createSystemStatus>[0]) {
    server.use(http.get("/api/health", () => HttpResponse.json(createSystemStatus(status))));
    const queryClient = createTestQueryClient();
    const answered = () =>
      waitFor(() => expect(queryClient.getQueryState(queryKeys.systemStatus())?.status).toBe("success"));
    return { view: renderWithAppState(<UnreadEditsStrip />, { queryClient }), answered };
  }

  it.each([
    ["every edit is in use", []],
    ["the server couldn't look", null],
  ])("shows nothing when %s", async (_, files) => {
    const { view, answered } = show({ unread_files: files });
    await answered();
    expect(view.queryByTestId("unread-edits")).toBeNull();
  });

  const rejected = { message: "bad port", rejected_at: SAVED + 1, file: "/config/hassette.toml", file_saved_at: SAVED };

  it("leaves it to the banner while a rejected config keeps any edit from loading", async () => {
    const { view, answered } = show({
      config_reload_error: rejected,
      unread_files: edited("hassette.toml", "motion.py"),
    });
    await answered();
    expect(view.queryByTestId("unread-edits")).toBeNull();
  });

  it("offers the reload again once something was saved after the rejection", async () => {
    const { view } = show({
      config_reload_error: rejected,
      unread_files: [{ file: "/config/hassette.toml", saved_at: SAVED + 60 }, ...edited("motion.py")],
    });
    expect((await view.findByTestId("unread-edits")).textContent).toContain("hassette.toml and motion.py have edits");
  });

  it("looks again as soon as the window gets focus back, however recent the last answer is", async () => {
    let files: ReturnType<typeof edited> = [];
    server.use(http.get("/api/health", () => HttpResponse.json(createSystemStatus({ unread_files: files }))));
    // The app's own client: its stale time is what would keep this from asking.
    const queryClient = createQueryClient();
    const view = renderWithAppState(<UnreadEditsStrip />, { queryClient });
    await waitFor(() => expect(queryClient.getQueryState(queryKeys.systemStatus())?.status).toBe("success"));

    files = edited("motion.py");
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    expect((await view.findByTestId("unread-edits")).textContent).toContain("motion.py has edits");
    focusManager.setFocused(undefined);
  });
});
