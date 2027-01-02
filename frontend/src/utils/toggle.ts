/** `open` with `key` added, or taken out if it's there. For lists where any number of rows can be open. */
export function toggled<K>(open: readonly K[], key: K): K[] {
  return open.includes(key) ? open.filter((each) => each !== key) : [...open, key];
}
