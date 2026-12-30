import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { Row } from "./row";

beforeEach(() => window.history.replaceState(null, "", "/"));
afterEach(() => window.getSelection()?.removeAllRanges());

function renderLink() {
  render(<Row icon={null} title="Porch light" href="/apps/porch" />);
  return screen.getByRole("link", { name: "Porch light" });
}

describe("Row", () => {
  it("follows its link on a click on its text", async () => {
    renderLink();
    await userEvent.click(screen.getByText("Porch light"));
    expect(window.location.pathname).toBe("/apps/porch");
  });

  it("stays on the page when the click ends a drag over its text", () => {
    renderLink();
    const text = screen.getByText("Porch light");
    window.getSelection()?.selectAllChildren(text);
    fireEvent.click(text, { detail: 1 });
    expect(window.location.pathname).toBe("/");
  });

  it("follows its link from the keyboard while its text is selected", async () => {
    const link = renderLink();
    window.getSelection()?.selectAllChildren(screen.getByText("Porch light"));
    link.focus();
    await userEvent.keyboard("{Enter}");
    expect(window.location.pathname).toBe("/apps/porch");
  });
});
