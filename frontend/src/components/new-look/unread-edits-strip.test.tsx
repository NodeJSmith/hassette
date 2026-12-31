import { waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { createSystemStatus } from "@/test/factories";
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
    let asked = 0;
    server.use(
      http.get("/api/health", () => {
        asked += 1;
        return HttpResponse.json(createSystemStatus(status));
      }),
    );
    return { view: renderWithAppState(<UnreadEditsStrip />), wasAsked: () => waitFor(() => expect(asked).toBe(1)) };
  }

  it.each([
    ["every edit is in use", []],
    ["the server couldn't look", null],
  ])("shows nothing when %s", async (_, files) => {
    const { view, wasAsked } = show({ unread_files: files });
    await wasAsked();
    expect(view.queryByTestId("unread-edits")).toBeNull();
  });

  const rejected = { message: "bad port", rejected_at: SAVED + 1, file: "/config/hassette.toml", file_saved_at: SAVED };

  it("leaves it to the banner while a rejected config keeps any edit from loading", async () => {
    const { view, wasAsked } = show({
      config_reload_error: rejected,
      unread_files: edited("hassette.toml", "motion.py"),
    });
    await wasAsked();
    expect(view.queryByTestId("unread-edits")).toBeNull();
  });

  it("offers the reload again once something was saved after the rejection", async () => {
    const { view } = show({
      config_reload_error: rejected,
      unread_files: [{ file: "/config/hassette.toml", saved_at: SAVED + 60 }, ...edited("motion.py")],
    });
    expect((await view.findByTestId("unread-edits")).textContent).toContain("hassette.toml and motion.py have edits");
  });
});
