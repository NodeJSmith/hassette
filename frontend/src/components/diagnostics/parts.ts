/** The parts of Hassette that hold services, and what each one does. Their order is `HASSETTE_PARTS`'. */

import type { components } from "@/api/generated-types";
import { HASSETTE_PARTS } from "@/utils/hassette-parts";

export type Part = components["schemas"]["HassettePart"];

interface PartCopy {
  /** What the part does, shown while nothing is wrong with it. */
  does: string;
  /** What a failed service in the part means for apps. */
  ifBroken: string;
}

export const PARTS: Record<Part, PartCopy> = {
  "Home Assistant": {
    does: "Keeps the connection to Home Assistant, and the device states.",
    ifBroken: "Handlers may not see changes, and calls to Home Assistant may fail.",
  },
  "Events and handlers": {
    does: "Passes events to the handlers that match, and runs them.",
    ifBroken: "Handlers may not run.",
  },
  Scheduler: { does: "Starts jobs when they’re due.", ifBroken: "Scheduled jobs may not run." },
  "App loading": {
    does: "Starts apps, and reloads them when a file changes.",
    ifBroken: "Apps may not start or reload.",
  },
  History: { does: "Saves runs, calls and restarts.", ifBroken: "Runs and calls may not be saved." },
  Logs: { does: "Saves log lines.", ifBroken: "Log lines may not be saved." },
  Integration: {
    does: "Shows the entities your apps create in Home Assistant.",
    ifBroken: "The entities your apps create may not update in Home Assistant.",
  },
  "Web UI and API": {
    does: "Serves this site and the command line.",
    ifBroken: "Parts of this site or the command line may not work.",
  },
};

export const PART_NAMES = HASSETTE_PARTS.filter((name): name is Part => name in PARTS);

/** A service whose failure means something narrower than its part's. */
export const SERVICE_IF_BROKEN: Record<string, string> = {
  FileWatcherService: "Editing an app won’t reload it until Hassette restarts.",
};
