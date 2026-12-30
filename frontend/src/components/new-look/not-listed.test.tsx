import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { NotListed } from "./not-listed";

describe("NotListed", () => {
  it("joins the counts into one sentence, each of them a link", async () => {
    const first = vi.fn();
    const last = vi.fn();
    render(
      <NotListed
        items={[
          { key: "own", text: "57 lines from Hassette itself", onSelect: first },
          { key: "routine", text: "3 routine runs", onSelect: vi.fn() },
          { key: "debug", text: "12 debug lines", onSelect: last },
        ]}
      />,
    );

    expect(screen.getByTestId("not-listed").textContent).toBe(
      "Not listed: 57 lines from Hassette itself, 3 routine runs and 12 debug lines.",
    );
    await userEvent.click(screen.getByRole("button", { name: "12 debug lines" }));
    expect(last).toHaveBeenCalledOnce();
    expect(first).not.toHaveBeenCalled();
  });

  it("shows nothing when nothing is left out", () => {
    render(<NotListed items={[]} />);
    expect(screen.queryByTestId("not-listed")).toBeNull();
  });
});
