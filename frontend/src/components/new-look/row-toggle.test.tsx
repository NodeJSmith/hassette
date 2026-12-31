import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RowToggle } from "./row-toggle";

afterEach(() => window.getSelection()?.removeAllRanges());

function renderRow() {
  const onToggle = vi.fn();
  render(
    <RowToggle open={false} onToggle={onToggle} className="">
      Porch light failed
    </RowToggle>,
  );
  return { row: screen.getByRole("button", { expanded: false }), onToggle };
}

describe("RowToggle", () => {
  it("toggles on a click, Enter and Space", async () => {
    const { row, onToggle } = renderRow();
    await userEvent.click(row);
    row.focus();
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard(" ");
    expect(onToggle).toHaveBeenCalledTimes(3);
  });

  it("stays as it is when the click ends a drag over its text", () => {
    const { row, onToggle } = renderRow();
    window.getSelection()?.selectAllChildren(row);
    fireEvent.click(row, { detail: 1 });
    expect(onToggle).not.toHaveBeenCalled();
  });

  it("toggles once for a double click", async () => {
    const { row, onToggle } = renderRow();
    await userEvent.dblClick(row);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });
});
