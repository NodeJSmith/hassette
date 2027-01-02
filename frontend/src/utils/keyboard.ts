const IS_MAC = /Mac|iPhone|iPad/.test(navigator.userAgent);
export const SHORTCUT_HINT = IS_MAC ? "⌘K" : "Ctrl+K";
