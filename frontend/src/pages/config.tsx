import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getConfig, type SystemConfig } from "../api/endpoints";
import { SearchBox } from "../components/new-look/filter-row";
import { NewLookPage, PageTitle, SectionHeading } from "../components/new-look/new-look-page";
import { NothingMatches, Panel } from "../components/new-look/panel";
import { ErrorAlert } from "../components/shared/error-alert";
import { Spinner } from "../components/shared/spinner";
import { useDocumentTitle } from "../hooks/use-document-title";
import { queryKeys } from "../lib/query-keys";
import { useAppStore } from "../state/store";
import { ConfigHeadline } from "./config-headline";
import { byPart, isOverride, matchesSearch, type Setting, settingsFrom } from "./config-model";
import { ConfigGroups, SettingList } from "./config-rows";

export function ConfigPage() {
  useDocumentTitle("Config");
  const {
    data: config,
    isPending: loading,
    error,
  } = useQuery({
    queryKey: queryKeys.config(),
    queryFn: getConfig,
    // Whether a saved file has been read is worked out per request, and nothing announces a save.
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
  });

  return (
    <NewLookPage testId="config-page">
      <PageTitle title="Config" />
      {loading && <Spinner />}
      {error && (
        <div className="mt-4">
          <ErrorAlert>{error.message}</ErrorAlert>
        </div>
      )}
      {config && <ConfigContent config={config} />}
    </NewLookPage>
  );
}

function ConfigContent({ config }: { config: SystemConfig }) {
  const [search, setSearch] = useState("");
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [openGroups, setOpenGroups] = useState<string[]>([]);
  useAppStore((s) => s.tick); // keeps "today" and "yesterday" current

  const settings = settingsFrom(config);
  const overrides = byPart(settings.filter(isOverride));
  const find = search.trim().toLowerCase();
  // A search covers every setting, so the overridden ones are found in their groups.
  const grouped = find
    ? settings.filter((setting) => matchesSearch(setting, find))
    : settings.filter((setting) => !isOverride(setting));
  const rows = {
    find,
    openKey,
    onToggle: (setting: Setting) => setOpenKey((key) => (key === setting.key ? null : setting.key)),
  };
  return (
    <>
      <ConfigHeadline
        config={config}
        settings={settings}
        overridden={`${overrides.length} of its ${settings.length} settings are overridden.`}
        nowMs={Date.now()}
      />
      {/* One element whichever list it heads, so typing doesn't remount the search box and drop focus. */}
      <div className="flex flex-wrap items-end justify-between gap-x-4">
        <SectionHeading>{find ? "All settings" : "Overrides"}</SectionHeading>
        <div className="mb-2.5 max-mobile:w-full">
          <SearchBox value={search} onChange={setSearch} label="Search settings" testId="config-search" />
        </div>
      </div>
      {!find && (
        <div data-testid="config-overrides">
          {overrides.length === 0 ? (
            <NothingMatches>Nothing is overridden: every setting is at its default.</NothingMatches>
          ) : (
            <Panel>
              <SettingList settings={overrides} {...rows} />
            </Panel>
          )}
        </div>
      )}
      {!find && <SectionHeading>Defaults</SectionHeading>}
      <div data-testid="config-groups">
        {grouped.length === 0 ? (
          <NothingMatches>No setting matches “{search.trim()}”.</NothingMatches>
        ) : (
          <ConfigGroups
            settings={grouped}
            openGroups={openGroups}
            onToggleGroup={(group) =>
              setOpenGroups((open) => (open.includes(group) ? open.filter((each) => each !== group) : [...open, group]))
            }
            {...rows}
          />
        )}
      </div>
      <p className="mt-[18px] mb-0 text-[15px] text-[var(--look-ink-dim)]">
        To change a setting, edit <code className="bg-transparent p-0">hassette.toml</code>. An app&rsquo;s own settings
        are on its page, under Config.
      </p>
    </>
  );
}
