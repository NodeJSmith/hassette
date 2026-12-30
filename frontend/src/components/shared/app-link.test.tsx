import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { createWouterMock } from "../../test/mock-wouter";
import { AppLink } from "./app-link";

vi.mock("wouter", () => createWouterMock());

describe("AppLink — basic href", () => {
  it("renders a link to /apps/:key with no extras", () => {
    const { container } = render(<AppLink appKey="my_app" />);
    const a = container.querySelector("a");
    expect(a?.getAttribute("href")).toBe("/apps/my_app");
  });

  it("renders appKey as children when no children given", () => {
    const { container } = render(<AppLink appKey="my_app" />);
    expect(container.querySelector("a")?.textContent).toBe("my_app");
  });
});
