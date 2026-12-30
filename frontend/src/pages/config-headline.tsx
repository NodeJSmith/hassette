/** Whether Hassette is using the latest edit to its settings: a headline when it isn't, one quiet line when it is. */

import { Link } from "wouter";

import type { SystemConfig } from "../api/endpoints";
import { Headline } from "../components/new-look/headline";
import { Panel } from "../components/new-look/panel";
import { TEXT_LINK_CLASS } from "../components/new-look/text-link";
import { momentText } from "../utils/day-time";
import { fileName } from "../utils/setting-value";
import type { Setting } from "./config-model";

const APPS_PATH = "/apps";

interface ConfigHeadlineProps {
  config: SystemConfig;
  settings: Setting[];
  /** "3 of its 101 settings are overridden." */
  overridden: string;
  nowMs: number;
}

export function ConfigHeadline({ config, settings, overridden, nowMs }: ConfigHeadlineProps) {
  const { reload_error: rejected, unread_files: unread, pending_restart: pending, last_read_at: readAt } = config;
  const when = (ts: number) => momentText(ts, nowMs);

  if (rejected) {
    const file = rejected.file ? fileName(rejected.file) : "Your config";
    const kept = readAt ? `the settings it read ${when(readAt)}` : "the settings it had";
    return (
      <>
        <Headline
          tone="bad"
          title="Your last edit isn't being used."
          detail={`${file} has a mistake, so Hassette kept ${kept}. Until you fix it, app changes won't load and a restart would fail.`}
        />
        <Panel testId="config-mistake">
          <div className="px-2 py-3">
            {rejected.file && (
              <p className="m-0 text-[var(--look-ink-dim)]">
                {rejected.file}
                {rejected.file_saved_at ? `, saved ${when(rejected.file_saved_at)}` : ""}
              </p>
            )}
            <pre className="m-0 mt-1 font-mono text-[15px] whitespace-pre-wrap">{rejected.message}</pre>
          </div>
        </Panel>
      </>
    );
  }

  if (unread.length > 0) {
    const [first, ...others] = unread;
    const rest = others.length === 0 ? "" : ` and ${others.length} other ${others.length === 1 ? "file" : "files"}`;
    const edit = first.saved_at
      ? `You saved ${fileName(first.file)}${rest} ${when(first.saved_at)}`
      : `You deleted ${fileName(first.file)}${rest}`;
    return (
      <Headline
        tone="warn"
        title="Your last edit hasn't been read."
        detail={
          <>
            {edit}
            {readAt ? `, and Hassette last read its settings ${when(readAt)}` : ""}. To use it, pick Reload changed on
            Apps.{" "}
            <Link href={APPS_PATH} className={TEXT_LINK_CLASS}>
              Go to Apps
            </Link>
            . {overridden}
          </>
        }
      />
    );
  }

  if (pending.length > 0) {
    const [first] = pending;
    const label = settings.find((setting) => setting.key === first.key)?.label ?? first.key;
    const one = pending.length === 1;
    return (
      <Headline
        tone="warn"
        title={one ? "1 change needs a restart." : `${pending.length} changes need a restart.`}
        detail={
          one
            ? `You changed ${label} ${when(first.changed_at)}. Hassette keeps using the old value until it restarts. ${overridden}`
            : `Hassette keeps using the old values until it restarts. ${overridden}`
        }
      />
    );
  }

  return (
    <p className="mt-1 mb-0 text-[15px] text-[var(--look-ink-dim)]" data-testid="config-in-use">
      <h1 className="m-0 inline font-[family-name:var(--look-font)] text-[length:inherit] font-normal text-inherit">
        Hassette is using your latest settings
      </h1>
      {readAt ? `, last read ${when(readAt)}` : ""}. {overridden}
    </p>
  );
}
