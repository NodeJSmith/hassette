import { useEffect, useState } from "react";

/** How long a search waits for the next letter before it's sent. */
export const SEARCH_DEBOUNCE_MS = 250;

/** `value` once it has stayed the same for `delayMs`. An empty one is returned at once, so clearing doesn't lag. */
export function useDebounced(value: string, delayMs: number = SEARCH_DEBOUNCE_MS): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    if (value === "") {
      setSettled(value);
      return;
    }
    const timer = setTimeout(() => setSettled(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return value === "" ? value : settled;
}
