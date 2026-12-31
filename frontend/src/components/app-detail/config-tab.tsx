/** An app's Config tab: the settings someone set, then the rest. Read-only. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getAppConfig } from "../../api/endpoints";
import { queryKeys } from "../../lib/query-keys";
import { nameList } from "../../utils/format";
import { fileName } from "../../utils/setting-value";
import { toggled } from "../../utils/toggle";
import { SectionHeading } from "../new-look/new-look-page";
import { NothingMatches, Panel } from "../new-look/panel";
import { RstText } from "../new-look/rst-text";
import { AllowedValues, SettingNote, SettingRow, SettingText } from "../new-look/setting-row";
import { ErrorAlert } from "../shared/error-alert";
import { Spinner } from "../shared/spinner";
import { type AppSetting, appSettings, type InstanceValue, isOverride } from "./config-model";

interface Props {
  appKey: string;
  /** Shows only this instance of an app with several. */
  instanceName?: string;
}

/** "Also set in hassette.toml", for a setting that was set to its default. */
function alsoSetNote({ kind, name }: NonNullable<AppSetting["alsoSet"]>): string {
  if (name) return `Also set in ${fileName(name)}`;
  if (kind === "argument") return "Also set in the code that starts Hassette";
  return kind === "config_file" ? "Also set in the config" : "Also set outside the config files";
}

/** Where a setting was set, for one that wasn't set in the config file. */
function sourceNote({ kind, name }: NonNullable<InstanceValue["elsewhere"]>): string {
  if (!name) return kind === "argument" ? "Set in the code that starts Hassette" : "Set outside the config files";
  return `From ${kind === "env_file" ? fileName(name) : name}`;
}

function Values({ setting }: { setting: AppSetting }) {
  const listed = setting.values.length > 1;
  return (
    <>
      {setting.values.map(({ instance, text, elsewhere }) => (
        <span key={instance} className="block">
          {listed && <span className="me-1.5 font-normal text-[var(--look-ink-dim)]">{instance}</span>}
          <SettingText text={text} />
          {listed && elsewhere && <SettingNote>{sourceNote(elsewhere)}</SettingNote>}
        </span>
      ))}
      {setting.set && setting.standard !== null && <SettingNote>Default: {setting.standard}</SettingNote>}
      {!listed && !setting.alsoSet && setting.values[0]?.elsewhere && (
        <SettingNote>{sourceNote(setting.values[0].elsewhere)}</SettingNote>
      )}
      {setting.alsoSet && <SettingNote>{alsoSetNote(setting.alsoSet)}</SettingNote>}
    </>
  );
}

function SettingsPanel({ settings }: { settings: AppSetting[] }) {
  const [open, setOpen] = useState<string[]>([]);
  return (
    <Panel>
      {settings.map((setting) => (
        <SettingRow
          key={setting.name}
          testId={`app-setting-${setting.name}`}
          name={<code>{setting.name}</code>}
          about={
            setting.about ? (
              <span className="whitespace-pre-line">
                <RstText text={setting.about} />
              </span>
            ) : undefined
          }
          value={<Values setting={setting} />}
          own={isOverride(setting)}
          details={setting.allowed.length > 0 ? <AllowedValues values={setting.allowed} /> : undefined}
          open={open.includes(setting.name)}
          onToggle={() => setOpen(toggled(open, setting.name))}
        />
      ))}
    </Panel>
  );
}

export function ConfigTab({ appKey, instanceName }: Props) {
  const { data, isPending, error } = useQuery({
    queryKey: queryKeys.appConfig(appKey),
    queryFn: ({ signal }) => getAppConfig(appKey, signal),
  });

  if (isPending) return <Spinner />;
  const readError = error && (
    <div className="mb-3" data-testid="config-tab-error">
      <ErrorAlert>{error.message}</ErrorAlert>
    </div>
  );
  if (!data) return readError;

  // An instance the config doesn't list shows them all.
  const matching = data.instances.filter((instance) => instance.instance_name === instanceName);
  const instances = matching.length > 0 ? matching : data.instances;
  const settings = appSettings({ ...data, instances });
  const overrides = settings.filter(isOverride);
  const rest = settings.filter((setting) => !isOverride(setting));
  const stopped = instances.filter((instance) => !instance.complete).map((instance) => instance.instance_name);

  return (
    <div data-look="new" className="pb-4" data-testid="config-tab-content">
      {readError}
      {!data.config_schema && (
        <p className="text-[15px] text-[var(--look-ink-dim)]">
          Hassette can&rsquo;t read what this app&rsquo;s settings are, so there are no descriptions or defaults. If its
          code isn&rsquo;t loaded, their values are hidden too.
        </p>
      )}
      {stopped.length > 0 && (
        <p className="text-[15px] text-[var(--look-ink-dim)]" data-testid="config-tab-stopped">
          Only what {nameList(stopped)}&rsquo;s config sets is known, because{" "}
          {stopped.length === 1 ? "it isn't" : "they aren't"} running. The other settings are shown at their defaults.
        </p>
      )}
      <SectionHeading>Overrides</SectionHeading>
      {overrides.length === 0 ? <NothingMatches>No overrides</NothingMatches> : <SettingsPanel settings={overrides} />}
      {rest.length > 0 && (
        <>
          <SectionHeading>Defaults</SectionHeading>
          <SettingsPanel settings={rest} />
        </>
      )}
      <p className="mt-[18px] mb-0 text-[15px] text-[var(--look-ink-dim)]">
        To change a setting, edit this app in <code className="bg-transparent p-0">hassette.toml</code>.
      </p>
    </div>
  );
}
