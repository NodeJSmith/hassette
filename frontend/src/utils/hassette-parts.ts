/**
 * Hassette's parts, named for what they do, in the order pages list them. The Config page groups settings by them
 * (`SettingGroup` in `hassette/config/setting_ui.py`), and Diagnostics is to group services and counters by the same
 * names. "Integration" holds no settings.
 */
export const HASSETTE_PARTS = [
  "Home Assistant",
  "Events and handlers",
  "Scheduler",
  "App loading",
  "History",
  "Logs",
  "Integration",
  "Web UI and API",
  "Command line",
  "Hassette itself",
] as const;

export type HassettePart = (typeof HASSETTE_PARTS)[number];
