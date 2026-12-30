import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { createWouterMock } from "../test/mock-wouter";
import { NotFoundPage } from "./not-found";

vi.mock("wouter", () => createWouterMock());

describe("NotFoundPage", () => {
  it("renders 404 heading", () => {
    const { getByRole } = render(<NotFoundPage />);
    expect(getByRole("heading", { name: "Page not found" })).toBeDefined();
  });

  it("renders 'There is nothing at this address.' message", () => {
    const { getByText } = render(<NotFoundPage />);
    expect(getByText("There is nothing at this address.")).toBeDefined();
  });

  it("renders a link back to apps", () => {
    const { getByRole } = render(<NotFoundPage />);
    const link = getByRole("link", { name: /back to apps/i });
    expect(link.getAttribute("href")).toBe("/apps");
  });

  it("renders within the page container", () => {
    const { getByTestId } = render(<NotFoundPage />);
    expect(getByTestId("not-found-page")).toBeDefined();
  });
});
