import type { LogCountGroup } from "@/api/endpoints";
import { Dropdown, type DropdownOption, MultiDropdown } from "@/components/new-look/dropdown";
import { FilterRow, SearchBox } from "@/components/new-look/filter-row";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { lastDotSegment } from "@/utils/format";

import {
  countListed,
  HASSETTE_APP,
  LEVEL_CHOICES,
  LEVEL_KEYS,
  type LogFilters,
  type LogScope,
  type LogSort,
} from "./logs-model";

interface LogFilterBarProps {
  filters: LogFilters;
  sort: LogSort;
  scope: LogScope;
  /** Unset until the counts are in; options then show none and stay enabled. */
  counts: readonly LogCountGroup[] | undefined;
  appName: (appKey: string | null) => string;
  onChange: (changes: Partial<LogFilters>) => void;
  onSort: (sort: LogSort) => void;
}

/** The App, Handler, Level and Sort dropdowns and the search. An app's Logs tab has no App dropdown. */
export function LogFilterBar({ filters, sort, scope, counts, appName, onChange, onSort }: LogFilterBarProps) {
  const count = (changes: Partial<LogFilters>) => counts && countListed(counts, { ...filters, ...changes }, scope);
  const oneApp = Boolean(scope.appKey || (filters.app && filters.app !== HASSETTE_APP));
  const groups = counts ?? [];

  const appKeys = new Set(groups.flatMap((group) => (group.app_key ? [group.app_key] : [])));
  if (filters.app && filters.app !== HASSETTE_APP) appKeys.add(filters.app);
  const appOptions: DropdownOption<string>[] = [
    ...[...appKeys].map((key) => ({ value: key, text: appName(key) })),
    { value: HASSETTE_APP, text: "Hassette" },
  ].sort((a, b) => a.text.localeCompare(b.text));

  const inApp = groups.filter(
    (group) =>
      !filters.app || (filters.app === HASSETTE_APP ? group.author === "framework" : group.app_key === filters.app),
  );
  const handlerNames = new Set(
    inApp.flatMap((group) => (group.handler_method ? [lastDotSegment(group.handler_method)] : [])),
  );
  if (filters.handler) handlerNames.add(filters.handler);

  const active = filters.app || filters.handler || filters.levels.length || filters.search;

  return (
    <FilterRow>
      {!scope.appKey && (
        <Dropdown
          label="App"
          options={[{ value: "", text: "All" }, ...appOptions].map((option) => ({
            ...option,
            // A handler belongs to an app, so picking an app drops it.
            count: count({ app: option.value, handler: "" }),
          }))}
          value={filters.app}
          defaultValue=""
          onChange={(app) => onChange({ app, handler: "" })}
          testId="logs-app"
        />
      )}
      <Dropdown
        label="Handler"
        options={[
          { value: "", text: "All" },
          ...[...handlerNames].sort((a, b) => a.localeCompare(b)).map((name) => ({ value: name, text: name })),
        ].map((option) => ({ ...option, count: count({ handler: option.value }) }))}
        value={filters.handler}
        defaultValue=""
        onChange={(handler) => onChange({ handler })}
        testId="logs-handler"
      />
      <MultiDropdown
        label="Level"
        noun="levels"
        options={LEVEL_KEYS.map((level) => ({
          value: level,
          text: LEVEL_CHOICES[level].text,
          count: count({ levels: [level] }),
        }))}
        values={filters.levels}
        onChange={(levels) => onChange({ levels })}
        testId="logs-level"
      />
      <Dropdown<LogSort>
        label="Sort"
        options={[
          { value: "newest", text: "Newest first" },
          { value: "oldest", text: "Oldest first" },
          { value: "level", text: "Level" },
          oneApp ? { value: "handler", text: "Handler" } : { value: "app", text: "App" },
        ]}
        value={sort}
        defaultValue="newest"
        onChange={onSort}
        testId="logs-sort"
      />
      {active && (
        <button
          type="button"
          className={TEXT_LINK_CLASS}
          onClick={() => onChange({ app: "", handler: "", levels: [], search: "" })}
        >
          Clear
        </button>
      )}
      <SearchBox
        value={filters.search}
        onChange={(search) => onChange({ search })}
        label="Search logs"
        testId="logs-search"
      />
    </FilterRow>
  );
}
