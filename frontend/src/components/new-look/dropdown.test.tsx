import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { MultiDropdown } from "./dropdown";

const OPTIONS = [
  { value: "ERROR", text: "Error", count: 2 },
  { value: "WARNING", text: "Warning", count: 5 },
  { value: "INFO", text: "Info", count: 9 },
  { value: "DEBUG", text: "Debug", count: 0 },
] as const;

type Level = (typeof OPTIONS)[number]["value"];

function Harness() {
  const [values, setValues] = useState<Level[]>([]);
  return <MultiDropdown label="Level" options={OPTIONS} values={values} onChange={setValues} noun="levels" />;
}

// An open menu hides the rest of the page from the accessibility tree, so the button is only asked for while closed.
const button = () => screen.getByRole("button", { name: /^Level:/ });
const option = (name: RegExp) => screen.getByRole("menuitemcheckbox", { name });

describe("MultiDropdown", () => {
  it("stays open while picking, and names up to two picks before counting them", async () => {
    render(<Harness />);
    expect(button().textContent).toBe("Level: All");

    await userEvent.click(button());
    await userEvent.click(option(/Warning/));
    await userEvent.click(option(/Error/));
    expect(screen.queryByRole("menu")).not.toBeNull();
    // The menu's order, not the order they were picked in.
    expect(screen.queryByText("Error, Warning")).not.toBeNull();

    await userEvent.click(option(/Info/));
    expect(screen.queryByText("3 levels")).not.toBeNull();
  });

  it("disables an option that would list nothing", async () => {
    render(<Harness />);
    await userEvent.click(button());
    expect(option(/Debug/).getAttribute("aria-disabled")).toBe("true");
  });
});
