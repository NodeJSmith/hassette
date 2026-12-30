import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { delay, http, HttpResponse } from "msw";
import type { ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAppStore } from "../../state/store";
import { createListener } from "../../test/factories";
import { server } from "../../test/server";
import { handlerLines } from "../../utils/handler-lines";
import { CodeTab, registeredIn } from "./code-tab";

// Mock shiki to avoid async highlighting in tests
vi.mock("shiki", () => ({
  createHighlighter: vi.fn().mockResolvedValue({
    codeToHtml: vi.fn().mockImplementation((code: string) => {
      const lines = code.split("\n");
      const lineSpans = lines
        .map((line) => {
          const escaped = line.replace(/</g, "&lt;").replace(/>/g, "&gt;");
          return `<span class="line">${escaped}</span>`;
        })
        .join("\n");
      return `<pre class="shiki"><code>${lineSpans}</code></pre>`;
    }),
    dispose: vi.fn(),
  }),
}));

// Mock useQueryParams — controls the ?line= param for code-tab
let mockLineParam: string | null = null;
vi.mock("../../hooks/use-query-params", () => ({
  useQueryParams: () => ({
    get: (key: string) => (key === "line" ? mockLineParam : null),
    set: vi.fn(),
  }),
}));

// jsdom implements neither.
const scrollTo = vi.fn();
const scrollIntoView = vi.fn();
window.HTMLElement.prototype.scrollTo = scrollTo;
window.HTMLElement.prototype.scrollIntoView = scrollIntoView;

// Long enough to observe the request in flight, short enough not to slow the suite.
const IN_FLIGHT_DELAY_MS = 100;
const SOURCE_ENDPOINT = "/api/apps/:app_key/source";

describe("CodeTab", () => {
  const defaultSource = {
    app_key: "test_app",
    filename: "test_app.py",
    content: "class TestApp:\n    def on_state_change(self):\n        pass\n",
    line_count: 3,
  };

  async function renderAndWaitForLoad(props: Partial<ComponentProps<typeof CodeTab>> = {}) {
    const result = render(<CodeTab appKey={defaultSource.app_key} lines={[]} {...props} />);
    await waitFor(() => {
      expect(screen.getByTestId("code-tab-content")).toBeDefined();
    });
    return result;
  }

  beforeEach(() => {
    mockLineParam = null;
    server.use(
      http.get(SOURCE_ENDPOINT, () => {
        return HttpResponse.json(defaultSource);
      }),
    );
  });

  it("shows loading spinner initially", () => {
    render(<CodeTab appKey={defaultSource.app_key} lines={[]} />);
    expect(screen.getByRole("status")).toBeDefined();
  });

  it("renders source code after loading", async () => {
    await renderAndWaitForLoad();
  });

  it("includes Shiki token color utilities for light and dark themes", async () => {
    await renderAndWaitForLoad();
    const contentWrapper = screen.getByTestId("code-tab-content").lastElementChild;
    expect(contentWrapper?.className).toContain(
      "[&_.shiki_span:not(.line):not(.line-num)]:text-[var(--shiki-light,var(--ink-1))]",
    );
    expect(contentWrapper?.className).toContain(
      "dark:[&_.shiki_span:not(.line):not(.line-num)]:text-[var(--shiki-dark,var(--ink-1))]",
    );
  });

  it("renders line numbers in gutter", async () => {
    await renderAndWaitForLoad();
    const gutterLines = screen.getAllByTestId(/^code-line-\d+$/);
    expect(gutterLines.length).toBe(defaultSource.line_count);
  });

  // jsdom has no layout, so the copy regression is pinned at the class level: a flex or grid `.line`
  // makes the browser serialize each token span onto its own line when a selection is copied.
  it("keeps code lines inline-level so copied text is not split between tokens", async () => {
    await renderAndWaitForLoad();
    const contentWrapper = screen.getByTestId("code-tab-content").lastElementChild;
    const lineDisplayClasses = (contentWrapper?.className ?? "")
      .split(/\s+/)
      .filter((cls) => /^\[&_\.line(-num)?\]:(inline-)?(flex|grid|block|inline-block)$/.test(cls));
    expect(lineDisplayClasses).toEqual(["[&_.line]:inline-block", "[&_.line-num]:inline-block"]);

    const line2 = screen.getByTestId("code-line-2");
    const codeText = Array.from(line2.childNodes)
      .filter((node) => !(node instanceof HTMLElement && node.classList.contains("line-num")))
      .map((node) => node.textContent)
      .join("");
    expect(codeText).toBe("    def on_state_change(self):");
    expect(codeText).not.toContain("\n");
  });

  it("shows error message when source file not found", async () => {
    server.use(
      http.get(SOURCE_ENDPOINT, () => {
        return HttpResponse.json({ detail: "not found" }, { status: 404 });
      }),
    );
    render(<CodeTab appKey={defaultSource.app_key} lines={[]} />);
    await waitFor(() => {
      expect(screen.getByTestId("code-tab-error")).toBeDefined();
    });
    expect(screen.getByTestId("code-tab-error").textContent).toContain("Source file not found");
  });

  it("shows the session-expired view instead of an inline error on a 401 that isn't Hassette's", async () => {
    useAppStore.setState({ sessionExpired: false });
    server.use(http.get(SOURCE_ENDPOINT, () => HttpResponse.json({}, { status: 401 })));
    render(<CodeTab appKey={defaultSource.app_key} lines={[]} />);
    await waitFor(() => expect(useAppStore.getState().sessionExpired).toBe(true));
    expect(screen.queryByTestId("code-tab-error")).toBeNull();
  });

  it("shows copy path button in header", async () => {
    await renderAndWaitForLoad();
    expect(screen.getByTestId("copy-path-btn")).toBeDefined();
  });

  it("offers to go to a handler registered in this file", async () => {
    const listeners = [createListener({ handler_method: "app.on_state_change", source_location: "test_app.py:2" })];
    await renderAndWaitForLoad({ lines: handlerLines(listeners, []) });
    expect(screen.getByTestId("code-handler").textContent).toBe("Go to a handler");
  });

  // CodeTab reads ?line= from URL instead of focusLine prop
  it("reads focusLine from ?line= query param and applies line--focus class", async () => {
    mockLineParam = "2";
    await renderAndWaitForLoad();
    await waitFor(() => {
      const line2 = screen.getByTestId("code-line-2");
      expect(line2.classList.contains("line--focus")).toBe(true);
    });
  });

  it("scrolls the code box to a picked line, and leaves the page where it is", async () => {
    scrollTo.mockClear();
    mockLineParam = "2";
    await renderAndWaitForLoad();
    await waitFor(() => expect(scrollTo).toHaveBeenCalled());
    expect(scrollTo.mock.contexts[0]).toBe(screen.getByLabelText("test_app.py"));
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("does not apply line--focus class when ?line= is absent", async () => {
    mockLineParam = null;
    await renderAndWaitForLoad();
    const line1 = screen.getByTestId("code-line-1");
    expect(line1.classList.contains("line--focus")).toBe(false);
  });

  it("aborts in-flight request on unmount", async () => {
    let requestSignal: AbortSignal | undefined;

    server.use(
      http.get(SOURCE_ENDPOINT, async ({ request }) => {
        requestSignal = request.signal;
        await delay(IN_FLIGHT_DELAY_MS);
        return HttpResponse.json(defaultSource);
      }),
    );

    const { unmount } = render(<CodeTab appKey={defaultSource.app_key} lines={[]} />);
    expect(screen.getByRole("status")).toBeDefined();

    await waitFor(() => expect(requestSignal).toBeDefined());
    unmount();

    expect(requestSignal!.aborted).toBe(true);
  });

  it("says the path was copied", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await renderAndWaitForLoad();

    fireEvent.click(screen.getByTestId("copy-path-btn"));

    await waitFor(() => expect(screen.getByTestId("copy-path-btn").textContent).toBe("Copied"));
    expect(writeText).toHaveBeenCalledWith(defaultSource.filename);
  });
});

describe("registeredIn", () => {
  it("lists each handler once, at its first line in the file shown", () => {
    const lines = handlerLines(
      [
        createListener({ listener_id: 1, handler_method: "a.App.on_motion", source_location: "/apps/a.py:30" }),
        createListener({ listener_id: 2, handler_method: "a.App.on_motion", source_location: "/apps/a.py:10" }),
        createListener({ listener_id: 3, handler_method: "a.App.on_door", source_location: "/apps/helpers.py:5" }),
      ],
      [],
    );

    expect(registeredIn(lines, "a.py")).toEqual([{ method: "a.App.on_motion", name: "on_motion", line: 10 }]);
  });
});
