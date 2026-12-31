// Generated from src/hassette/parts.py by scripts/export_schemas.py. Do not edit.

export const PARTS = [
  {
    "name": "Home Assistant",
    "services": {
      "does": "Keeps the connection to Home Assistant, and the entity states.",
      "ifBroken": "Handlers may not see changes, and calls to Home Assistant may fail."
    },
    "settings": "How Hassette connects to Home Assistant.",
    "countsNote": null
  },
  {
    "name": "Events and handlers",
    "services": {
      "does": "Passes events to the handlers that match, and runs them.",
      "ifBroken": "Handlers may not run."
    },
    "settings": "How handlers run, and which events are ignored.",
    "countsNote": null
  },
  {
    "name": "Scheduler",
    "services": {
      "does": "Starts jobs when they're due.",
      "ifBroken": "Scheduled jobs may not run."
    },
    "settings": "How long a job can run, and when it counts as late.",
    "countsNote": null
  },
  {
    "name": "App loading",
    "services": {
      "does": "Starts apps, and reloads them when a file changes.",
      "ifBroken": "Apps may not start or reload."
    },
    "settings": "Where apps are, and when they reload.",
    "countsNote": null
  },
  {
    "name": "History",
    "services": {
      "does": "Saves runs, calls and restarts.",
      "ifBroken": "Runs and calls may not be saved."
    },
    "settings": "How long runs and calls are kept.",
    "countsNote": "Records that couldn't be saved. What they describe still happened."
  },
  {
    "name": "Logs",
    "services": {
      "does": "Saves log lines.",
      "ifBroken": "Log lines may not be saved."
    },
    "settings": "How much is logged, and for how long it's kept.",
    "countsNote": null
  },
  {
    "name": "Integration",
    "services": {
      "does": "Shows the entities your apps create in Home Assistant.",
      "ifBroken": "The entities your apps create may not update in Home Assistant."
    },
    "settings": null,
    "countsNote": null
  },
  {
    "name": "Web UI and API",
    "services": {
      "does": "Serves this site and the command line.",
      "ifBroken": "Parts of this site or the command line may not work."
    },
    "settings": "How this site is served, and who can open it.",
    "countsNote": null
  },
  {
    "name": "Command line",
    "services": null,
    "settings": "How the hassette command reaches Hassette.",
    "countsNote": null
  },
  {
    "name": "Hassette itself",
    "services": null,
    "settings": "Its folders, timezone, and how it starts and stops.",
    "countsNote": null
  }
] as const;

export const SERVICE_IF_BROKEN = {
  "FileWatcherService": "Editing an app won't reload it until Hassette restarts."
} as const;

export const FREEZES = {
  "part": "Events and handlers",
  "name": "Freezes",
  "meaning": "One slow piece of code held everything else up, events and jobs included."
} as const;
