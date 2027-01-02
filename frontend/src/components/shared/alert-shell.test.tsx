import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AlertShell } from "./alert-shell";

const ALERT_SHELL_TEST_ID = "alert-shell";

describe("AlertShell", () => {
  it("renders children inside the shared shell", () => {
    const { getByTestId } = render(
      <AlertShell tone="danger" data-testid={ALERT_SHELL_TEST_ID}>
        boom
      </AlertShell>,
    );
    const el = getByTestId(ALERT_SHELL_TEST_ID);
    expect(el.textContent).toBe("boom");
    expect(el.className).toContain("rounded-xl");
  });

  it("applies the danger background token", () => {
    const { getByTestId } = render(
      <AlertShell tone="danger" data-testid={ALERT_SHELL_TEST_ID}>
        x
      </AlertShell>,
    );
    expect(getByTestId(ALERT_SHELL_TEST_ID).className).toContain("bg-[var(--look-head-bad)]");
  });

  it("applies the warning background token", () => {
    const { getByTestId } = render(
      <AlertShell tone="warning" data-testid={ALERT_SHELL_TEST_ID}>
        x
      </AlertShell>,
    );
    expect(getByTestId(ALERT_SHELL_TEST_ID).className).toContain("bg-[var(--look-head-warn)]");
  });

  it("lets className override the shell's own geometry", () => {
    // The className contract promises twMerge ordering, so a conflicting utility wins. Pinned
    // because callers rely on it to drop or shrink the standalone bottom margin.
    const { getByTestId } = render(
      <AlertShell tone="warning" className="mb-0 rounded-sm" data-testid={ALERT_SHELL_TEST_ID}>
        nested
      </AlertShell>,
    );
    const el = getByTestId(ALERT_SHELL_TEST_ID);
    expect(el.className).toContain("mb-0");
    expect(el.className).not.toContain("mb-4");
    expect(el.className).toContain("rounded-sm");
    expect(el.className).not.toContain("rounded-xl");
  });

  it("forwards role and extra classes", () => {
    const { getByTestId } = render(
      <AlertShell tone="warning" role="alert" className="text-[var(--look-warn)]" data-testid={ALERT_SHELL_TEST_ID}>
        blocked
      </AlertShell>,
    );
    const el = getByTestId(ALERT_SHELL_TEST_ID);
    expect(el.getAttribute("role")).toBe("alert");
    expect(el.className).toContain("text-[var(--look-warn)]");
  });
});
