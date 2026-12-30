import { screen } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAppStore } from "../../state/store";
import { createWouterMock } from "../../test/mock-wouter";
import { renderWithAppState } from "../../test/render-helpers";
import { BackLink, TopBarSlotContext } from "./back-link";
import { TopBar } from "./top-bar";

const location = { value: "/apps" };
vi.mock("wouter", () => createWouterMock({ useLocation: () => [location.value, vi.fn()] }));

const windowParam: { value: string | null } = { value: null };
vi.mock("../../hooks/use-query-params", () => ({
  useQueryParams: () => ({ get: () => windowParam.value, set: vi.fn() }),
}));

const crumbs = { value: [{ label: "apps" }] as { label: string; href?: string }[] };
vi.mock("../../hooks/use-breadcrumbs", () => ({
  useBreadcrumbs: () => crumbs.value,
}));

beforeEach(() => {
  location.value = "/apps";
  windowParam.value = null;
  crumbs.value = [{ label: "apps" }];
});

function renderBar() {
  return renderWithAppState(<TopBar onOpenJump={vi.fn()} slotRef={vi.fn()} />);
}

/** The bar and a page that wants a way back, wired as the shell wires them. */
function BarWithPage() {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  return (
    <>
      <TopBar onOpenJump={vi.fn()} slotRef={setSlot} />
      <TopBarSlotContext.Provider value={slot}>
        <BackLink href="/apps">Apps</BackLink>
      </TopBarSlotContext.Provider>
    </>
  );
}

describe("TopBar", () => {
  it.each(["/apps", "/logs", "/diagnostics", "/apps/stair_lights", "/apps/stair_lights/logs"])(
    "has the time range on %s",
    (path) => {
      location.value = path;
      renderBar();
      expect(screen.getByTestId("time-preset-selector")).toBeDefined();
    },
  );

  it.each(["/config", "/apps/stair_lights/config", "/apps/stair_lights/code"])(
    "leaves the time range out on %s",
    (path) => {
      location.value = path;
      renderBar();
      expect(screen.queryByTestId("time-preset-selector")).toBeNull();
      expect(screen.getByTestId("jump-to")).toBeDefined();
    },
  );

  it("applies a ?window= link even where the time range isn't shown", () => {
    location.value = "/config";
    windowParam.value = "7d";
    renderBar();
    expect(useAppStore.getState().urlWindowParam).toBe("7d");
  });

  it("shows breadcrumbs only below a top-level page", () => {
    renderBar();
    expect(screen.queryByTestId("breadcrumbs")).toBeNull();
  });

  it("shows the breadcrumbs of a page beneath another", () => {
    crumbs.value = [{ label: "apps", href: "/apps" }, { label: "stair_lights" }];
    renderBar();
    expect(screen.getByTestId("breadcrumbs").textContent).toContain("stair_lights");
  });

  it("puts a page's link back at the start of the bar", () => {
    renderWithAppState(<BarWithPage />);
    const link = screen.getByRole("link", { name: "Apps" });
    expect(screen.getByTestId("top-bar").firstElementChild?.contains(link)).toBe(true);
  });
});
