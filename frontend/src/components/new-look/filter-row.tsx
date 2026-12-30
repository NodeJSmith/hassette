import type { ReactNode } from "react";

/** The row of dropdowns above a list, with a `SearchBox` at its far end. On a phone the search takes its own line. */
export function FilterRow({ children }: { children: ReactNode }) {
  return <div className="mb-3 flex flex-wrap items-center gap-2.5 max-mobile:gap-x-1.5">{children}</div>;
}

interface SearchBoxProps {
  value: string;
  onChange: (value: string) => void;
  /** What the box says it searches: "Search", unless it covers more than the list under it. */
  placeholder?: string;
  label: string;
  testId?: string;
}

export function SearchBox({ value, onChange, placeholder = "Search", label, testId }: SearchBoxProps) {
  return (
    <input
      type="search"
      className="ms-auto min-h-11 w-[230px] max-w-full rounded-lg border border-[var(--look-edge)] bg-[var(--look-panel)] px-[13px] py-2 text-[var(--look-ink)] shadow-[var(--look-raise-small)] placeholder:text-[var(--look-ink-dim)] max-mobile:w-full"
      placeholder={placeholder}
      aria-label={label}
      value={value}
      onChange={(event) => onChange(event.currentTarget.value)}
      data-testid={testId}
    />
  );
}
