// Root of the published Hassette documentation site.
export const DOCS_URL = "https://hassette.readthedocs.io";

/** What "Reload all" asks first, wherever it's offered. */
export const RELOAD_ALL_CONFIRM = {
  title: "Reload every app?",
  body: "Loads edited code and config from disk, then restarts every running or failed app. Apps you stopped stay stopped. Hassette stays connected to Home Assistant.",
  label: "Reload all",
};
