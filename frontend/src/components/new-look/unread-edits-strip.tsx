import { useQuery } from "@tanstack/react-query";

import { getSystemStatus, type SystemStatus } from "@/api/endpoints";
import { ReloadChangedButton } from "@/components/shared/reload-changed-button";
import { queryKeys } from "@/lib/query-keys";
import { nameList } from "@/utils/format";
import { fileName } from "@/utils/setting-value";

import { MAIN_PILL_CLASS } from "./new-look-page";

type UnreadFile = NonNullable<SystemStatus["unread_files"]>[number];

/** How many files a sentence names before it counts the rest. */
const NAMED_FILES = 3;

/**
 * The files with edits that aren't in use. None while the config stands rejected and nothing was saved since: no edit
 * loads until the mistake is fixed, and the banner on every page says so.
 */
export function useUnreadFiles(): UnreadFile[] {
  const { data } = useQuery({
    queryKey: queryKeys.systemStatus(),
    queryFn: ({ signal }) => getSystemStatus(signal),
    // The server looks at the disk when asked, and nothing announces a save, so a recent answer may already be wrong.
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
  });
  const files = data?.unread_files ?? [];
  const rejectedAt = data?.config_reload_error?.rejected_at;
  // A deleted file has no time to compare, and deleting it may be the fix.
  const stuck = rejectedAt !== undefined && !files.some((file) => (file.saved_at ?? Infinity) > rejectedAt);
  return stuck ? [] : files;
}

function listed(files: UnreadFile[]): string {
  const names = files.slice(0, NAMED_FILES).map((file) => fileName(file.file));
  const more = files.length - names.length;
  const parts = more > 0 ? [...names, `${more} other ${more === 1 ? "file" : "files"}`] : names;
  return nameList(parts);
}

/** What the strip says: which files were edited, and which deleted ones Hassette still uses. */
export function unreadText(files: UnreadFile[]): string {
  const deleted = files.filter((file) => file.saved_at === null || file.saved_at === undefined);
  const edited = files.filter((file) => !deleted.includes(file));
  return [
    edited.length > 0 && `${listed(edited)} ${edited.length === 1 ? "has" : "have"} edits that aren’t in use.`,
    deleted.length > 0 &&
      `${listed(deleted)} ${deleted.length === 1 ? "was deleted but is" : "were deleted but are"} still in use.`,
  ]
    .filter(Boolean)
    .join(" ");
}

/** Says which saved files aren't in use yet, with the button that loads them. */
export function UnreadEditsStrip() {
  const files = useUnreadFiles();
  if (files.length === 0) return null;

  return (
    <div
      className="my-[22px] flex flex-wrap items-center justify-between gap-x-5 gap-y-2 rounded-2xl bg-[var(--look-head-warn)] px-5 py-3 shadow-[inset_0_0_0_1px_var(--look-head-warn-edge)]"
      data-testid="unread-edits"
    >
      <p className="m-0 min-w-0 break-words">{unreadText(files)}</p>
      <ReloadChangedButton className={MAIN_PILL_CLASS} testId="btn-load-edits" />
    </div>
  );
}
