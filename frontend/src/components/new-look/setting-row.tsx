import { Fragment, type ReactNode } from "react";

import { cn } from "@/lib/utils";

import { SECRET_TEXT } from "../../utils/setting-value";
import { OpenRow } from "./open-row";

const COLUMNS = "grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-x-3.5 gap-y-0.5 px-2 py-[9px] max-mobile:grid-cols-1";

// Nearly every name here is one from code, so none is tinted.
const PLAIN_CODE = "[&_code]:bg-transparent [&_code]:p-0";

interface SettingRowProps {
  /** The setting's name. */
  name: ReactNode;
  /** A dimmer line under the name, such as what the setting does. */
  about?: ReactNode;
  /** The value, with anything said about it (its default, a waiting change) in a `SettingNote`. */
  value: ReactNode;
  /** Someone set it, so the value is in full ink. A default is quieter. */
  own: boolean;
  /** What opens under the row. Without it the row doesn't open. */
  details?: ReactNode;
  open?: boolean;
  onToggle?: () => void;
  testId?: string;
}

/** A setting and its value. */
export function SettingRow({ name, about, value, own, details, open = false, onToggle, testId }: SettingRowProps) {
  const summary = (
    <>
      <span className={cn("min-w-0", PLAIN_CODE)}>
        <span className="block text-base font-semibold">{name}</span>
        {about && <span className="block text-pretty text-[var(--look-ink-dim)]">{about}</span>}
      </span>
      <span
        className={cn("min-w-0 text-end max-mobile:text-start", own ? "font-semibold" : "text-[var(--look-ink-dim)]")}
      >
        {value}
      </span>
    </>
  );

  if (details === undefined) {
    return (
      <div className={cn("grid border-t border-[var(--look-line)] first:border-t-0", COLUMNS)} data-testid={testId}>
        {summary}
      </div>
    );
  }
  return (
    <OpenRow open={open} onToggle={() => onToggle?.()} summary={summary} className={COLUMNS} testId={testId}>
      <div className={cn("max-w-[76ch] px-2 pb-3.5 text-[15px] [&_p]:my-1", PLAIN_CODE)}>{details}</div>
    </OpenRow>
  );
}

/** A smaller line under a setting's value. */
export function SettingNote({ tone = "dim", children }: { tone?: "dim" | "warn"; children: ReactNode }) {
  return (
    <span
      className={cn(
        "block text-[15px]",
        tone === "warn" ? "font-semibold text-[var(--look-warn)]" : "font-normal text-[var(--look-ink-dim)]",
      )}
    >
      {children}
    </span>
  );
}

/** A value's words, quieter when they stand in for a secret. */
export function SettingText({ text }: { text: string }) {
  return text === SECRET_TEXT ? <span className="font-normal text-[var(--look-ink-dim)]">{text}</span> : text;
}

/** What an opened setting can be set to, for one limited to a few values. */
export function AllowedValues({ values }: { values: readonly string[] }) {
  return (
    <p className="text-[var(--look-ink-dim)]">
      Can be{" "}
      {values.map((value, index) => (
        <Fragment key={value}>
          {index > 0 && (index === values.length - 1 ? " or " : ", ")}
          <code>{value}</code>
        </Fragment>
      ))}
    </p>
  );
}
