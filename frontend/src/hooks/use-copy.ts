import { useCallback, useEffect, useRef, useState } from "react";

/** How long the ✓ confirmation stays up after a copy. */
export const COPY_CONFIRM_MS = 1500;

/** Copies `text`, and says so for a moment. Does nothing where the clipboard is off limits (plain HTTP). */
export function useCopy(text: string) {
  const [copied, setCopied] = useState(false);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  // A new value hasn't been copied yet; the cleanup also drops a pending dismissal on unmount.
  useEffect(() => {
    setCopied(false);
    return () => clearTimeout(timeoutRef.current);
  }, [text]);

  const copy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      clearTimeout(timeoutRef.current);
      timeoutRef.current = setTimeout(() => {
        setCopied(false);
      }, COPY_CONFIRM_MS);
    } catch {
      /* clipboard unavailable */
    }
  }, [text]);

  return { copied, copy };
}
