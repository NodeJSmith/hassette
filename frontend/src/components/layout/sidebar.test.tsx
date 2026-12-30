import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAppStore } from "../../state/store";
import { createWouterMock } from "../../test/mock-wouter";
import { mockMediaQueryMatches, renderWithAppState } from "../../test/render-helpers";
import { NAV_PAGES } from "../../utils/app-routes";
import { Sidebar } from "./sidebar";

vi.mock("wouter", () =>
  createWouterMock({
    useLocation: vi.fn().mockReturnValue(["/", vi.fn()]),
    useSearch: vi.fn().mockReturnValue(""),
  }),
);

const wouter = await import("wouter");
const useLocation = vi.mocked(wouter.useLocation);

beforeEach(() => {
  useLocation.mockReturnValue(["/", vi.fn()]);
});

afterEach(() => {
  vi.restoreAllMocks();
});

function renderSidebar(onOpenJump = vi.fn()) {
  return renderWithAppState(<Sidebar onOpenJump={onOpenJump} mainContentId="main" />);
}

describe("Sidebar", () => {
  it.each(NAV_PAGES)("links to $label", ({ path, label }) => {
    renderSidebar();
    expect(screen.getByRole("link", { name: label }).getAttribute("href")).toBe(path);
  });

  it("marks the current page, including from a page beneath it", () => {
    useLocation.mockReturnValue(["/apps/stair_lights", vi.fn()]);
    renderSidebar();
    expect(screen.getByRole("link", { name: "Apps" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "Logs" }).getAttribute("aria-current")).toBeNull();
  });

  it("shows the version and the theme switch", () => {
    useAppStore.setState({ systemVersion: "1.2.3" });
    renderSidebar();
    expect(screen.getByTestId("server-version").textContent).toContain("Version 1.2.3");
    expect(screen.getByTestId("theme-toggle")).toBeDefined();
  });

  it("has one connection status", () => {
    renderSidebar();
    expect(screen.getAllByRole("status")).toHaveLength(1);
  });
});

describe("Sidebar on a phone", () => {
  beforeEach(() => mockMediaQueryMatches(true));

  it("keeps the pages behind a menu button and the status in the header", async () => {
    const user = userEvent.setup();
    renderSidebar();
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    expect(screen.getByTestId("ws-indicator")).toBeDefined();

    await user.click(screen.getByRole("button", { name: "Menu" }));

    expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeDefined();
    expect(screen.getByTestId("theme-toggle")).toBeDefined();
  });

  it("closes the menu on Escape and returns focus to the button", async () => {
    const user = userEvent.setup();
    renderSidebar();
    const button = screen.getByRole("button", { name: "Menu" });

    await user.click(button);
    await user.keyboard("{Escape}");

    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it("opens Jump to from the search icon", async () => {
    const user = userEvent.setup();
    const onOpenJump = vi.fn();
    renderSidebar(onOpenJump);

    await user.click(screen.getByRole("button", { name: "Jump to" }));

    expect(onOpenJump).toHaveBeenCalled();
  });
});
