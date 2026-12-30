/** The Config page's lists: one row per setting, and the closed groups that hold the defaults. */

import { OpenRow } from "../components/new-look/open-row";
import { Panel } from "../components/new-look/panel";
import { SettingNote, SettingRow } from "../components/new-look/setting-row";
import { HASSETTE_PARTS, type HassettePart } from "../utils/hassette-parts";
import { parseRstInline } from "../utils/rst-inline";
import { SECRET_TEXT, type Setting, type SettingSource } from "./config-model";

/** What each group holds, said on its closed row. */
const GROUP_ABOUT: Record<Exclude<HassettePart, "Integration">, string> = {
  "Home Assistant": "How Hassette connects to Home Assistant.",
  "Events and handlers": "How handlers run, and which events are ignored.",
  Scheduler: "How long a job can run, and when it counts as late.",
  "App loading": "Where apps are, and when they reload.",
  History: "How long runs and calls are kept.",
  Logs: "How much is logged, and for how long it's kept.",
  "Web UI and API": "How this site is served, and who can open it.",
  "Command line": "How the hassette command reaches Hassette.",
  "Hassette itself": "Its folders, timezone, and how it starts and stops.",
};

/** A long name from code wraps after a dot or an underscore rather than mid-word. */
const breakable = (name: string) =>
  name.split(/(?<=[._])/).map((part, index) => (
    <span key={index}>
      {part}
      <wbr />
    </span>
  ));

interface RowsProps {
  /** The lower-case search, or "". */
  find: string;
  openKey: string | null;
  onToggle: (setting: Setting) => void;
}

function sourceText({ kind, name }: SettingSource) {
  if (name === null || name === undefined) {
    return kind === "argument" ? "in the code that starts Hassette" : "outside the config files";
  }
  if (kind === "env_var") {
    return (
      <>
        by the environment variable <code>{breakable(name)}</code>
      </>
    );
  }
  if (kind === "cli_flag") {
    return (
      <>
        by the <code>{name}</code> flag
      </>
    );
  }
  return (
    <>
      in <code>{name}</code>
    </>
  );
}

function SettingDetails({ setting }: { setting: Setting }) {
  return (
    <>
      <p>
        {parseRstInline(setting.about).map((segment, index) =>
          segment.kind === "code" ? <code key={index}>{segment.text}</code> : segment.text,
        )}
      </p>
      <p className="text-[var(--look-ink-dim)]">
        <code>{breakable(setting.key)}</code>
        {setting.source && <>, set {sourceText(setting.source)}</>}
      </p>
    </>
  );
}

function SettingValue({ setting }: { setting: Setting }) {
  const { value, standard, source, pending } = setting;
  return (
    <>
      <span className={value === SECRET_TEXT ? "font-normal text-[var(--look-ink-dim)]" : undefined}>{value}</span>
      {pending ? (
        <SettingNote tone="warn">{pending.next} after a restart</SettingNote>
      ) : (
        source && standard !== null && <SettingNote>Default: {standard}</SettingNote>
      )}
    </>
  );
}

export function SettingList({ settings, find, openKey, onToggle }: RowsProps & { settings: Setting[] }) {
  return settings.map((setting) => {
    const open = openKey === setting.key;
    // When only the official name matched, the row shows it, so the reader can see why it's listed.
    const showKey = !open && find !== "" && setting.key.includes(find) && !setting.label.toLowerCase().includes(find);
    return (
      <SettingRow
        key={setting.key}
        testId={`setting-${setting.key}`}
        name={setting.label}
        about={showKey ? <code>{breakable(setting.key)}</code> : undefined}
        value={<SettingValue setting={setting} />}
        own={setting.source !== null}
        open={open}
        onToggle={() => onToggle(setting)}
        details={<SettingDetails setting={setting} />}
      />
    );
  });
}

interface ConfigGroupsProps extends RowsProps {
  settings: Setting[];
  openGroups: string[];
  onToggleGroup: (group: HassettePart) => void;
}

/** The settings by part. Closed, a group says how many it has; a search opens every group with a match. */
export function ConfigGroups({ settings, openGroups, onToggleGroup, ...rows }: ConfigGroupsProps) {
  const searching = rows.find !== "";
  return (
    <Panel>
      {HASSETTE_PARTS.map((group) => {
        const held = settings.filter((setting) => setting.group === group);
        if (held.length === 0) return null;
        const noun = searching ? ["match", "matches"] : ["setting", "settings"];
        return (
          <OpenRow
            key={group}
            testId={`config-group-${group}`}
            open={searching || openGroups.includes(group)}
            // A search holds every group with a match open.
            onToggle={() => !searching && onToggleGroup(group)}
            className="grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3.5 px-2 py-[9px]"
            summary={
              <>
                <span className="min-w-0">
                  <span className="block text-[17px] font-semibold">{group}</span>
                  <span className="block text-pretty text-[var(--look-ink-dim)]">
                    {group !== "Integration" && GROUP_ABOUT[group]}
                  </span>
                </span>
                <span className="text-[15px] whitespace-nowrap text-[var(--look-ink-dim)]">
                  {held.length} {noun[held.length === 1 ? 0 : 1]}
                </span>
              </>
            }
          >
            <div className="mb-2.5 ms-5 border-s-2 border-[var(--look-line)] ps-2.5 max-mobile:ms-1.5">
              <SettingList settings={held} {...rows} />
            </div>
          </OpenRow>
        );
      })}
    </Panel>
  );
}
