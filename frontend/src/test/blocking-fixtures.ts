/** Factories for event-loop blocking findings and unattributed stalls. */

import type { components } from "../api/generated-types";
import { FIXED_TEST_TIMESTAMP } from "./factories";

type BlockingFrameRef = components["schemas"]["BlockingFrameRef"];
type UnattributedStall = components["schemas"]["UnattributedStall"];

export function createFrameRef(overrides: Partial<BlockingFrameRef> = {}): BlockingFrameRef {
  return {
    filename: "/apps/calendar_service.py",
    lineno: 98,
    function: "get_calendar_events",
    module: "calendar_service",
    display_path: "calendar_service.py",
    ...overrides,
  } satisfies BlockingFrameRef;
}

export function createUnattributedStall(overrides: Partial<UnattributedStall> = {}): UnattributedStall {
  return {
    detected_ts: FIXED_TEST_TIMESTAMP,
    tier: "watchdog",
    reason: "displaced",
    stall_duration_ms: 5000,
    primitive: null,
    app_frame: null,
    stack: [],
    ...overrides,
  } satisfies UnattributedStall;
}
