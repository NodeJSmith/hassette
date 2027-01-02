/**
 * Vitest setup file — polyfills for jsdom environment and MSW server lifecycle.
 *
 * jsdom does not provide requestAnimationFrame/cancelAnimationFrame,
 * which React uses internally for scheduling. Without these
 * stubs, hook cleanup timers that fire after test teardown cause
 * "cancelAnimationFrame is not defined" unhandled errors.
 *
 * MSW (Mock Service Worker) intercepts all fetch calls at the network level
 * during tests. Default handlers are defined in src/test/handlers.ts.
 * Tests that need custom responses use `server.use(...)` for per-test overrides.
 */

import { afterAll, afterEach, beforeAll } from "vitest";

import { initialState, useAppStore } from "./state/store";
import { server } from "./test/server";

globalThis.requestAnimationFrame = (cb: FrameRequestCallback): number => {
  return setTimeout(cb, 0) as unknown as number;
};

globalThis.cancelAnimationFrame = (id: number): void => {
  clearTimeout(id);
};

// jsdom does not provide ResizeObserver — stub it for components that use it.
globalThis.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// jsdom has no layout, so nothing ever comes into view. A test that needs it to stubs its own.
globalThis.IntersectionObserver = class IntersectionObserver {
  readonly root = null;
  readonly rootMargin = "";
  readonly scrollMargin = "";
  readonly thresholds = [];
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
};

// jsdom does not implement scrollIntoView — cmdk (shadcn Command) calls it when the
// active item changes to keep the selection in view.
Element.prototype.scrollIntoView = () => {};

// jsdom does not implement the Pointer Events capture methods, which the Radix primitives call on
// pointerdown. userEvent.click() dispatches pointer events, so it needs them.
Element.prototype.setPointerCapture = () => {};
Element.prototype.releasePointerCapture = () => {};
Element.prototype.hasPointerCapture = () => false;

// jsdom does not provide matchMedia — stub it for useMediaQuery and components
// that depend on it. Always returns false (desktop viewport) by default.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    onchange: null,
    dispatchEvent: () => false,
  }),
});

beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});

afterEach(() => {
  server.resetHandlers();

  // Reset the Zustand app store between tests.
  //
  // initialState() also reads real localStorage for theme/timePreset, so clear
  // it too — otherwise "defaults" silently means "whatever a prior test in this file wrote."
  localStorage.clear();
  useAppStore.setState(initialState());
});

afterAll(() => {
  server.close();
});
