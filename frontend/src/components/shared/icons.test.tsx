import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { IconRefresh, IconWarning } from "./icons";

/** Every icon built on the shared `StrokeIcon` wrapper. */
const STROKE_ICONS = [IconRefresh, IconWarning];

const STROKE_ICON_CASES = STROKE_ICONS.map((Icon) => [Icon.name, Icon] as const);

describe("Icons smoke tests", () => {
  it.each(STROKE_ICON_CASES)("%s renders an SVG element", (_name, Icon) => {
    const { container } = render(<Icon />);
    expect(container.querySelector("svg")).not.toBeNull();
  });

  it.each(STROKE_ICON_CASES)("%s carries the shared wrapper classes", (_name, Icon) => {
    const { container } = render(<Icon />);
    const svg = container.querySelector("svg");
    expect(svg?.getAttribute("class")?.split(/\s+/)).toEqual(
      expect.arrayContaining(["size-4", "shrink-0", "align-middle"]),
    );
  });

  it.each(STROKE_ICON_CASES)("%s has aria-hidden='true'", (_name, Icon) => {
    const { container } = render(<Icon />);
    expect(container.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
  });
});
