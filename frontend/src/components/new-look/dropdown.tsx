import { Check, ChevronDown } from "lucide-react";
import { DropdownMenu } from "radix-ui";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface DropdownOption<V extends string> {
  value: V;
  text: string;
  /** How many entries picking this would show. An option with 0 is disabled unless it's picked. */
  count?: number;
}

interface DropdownProps<V extends string> {
  /** What it filters, sorts or picks, shown before the choice. */
  label: string;
  options: readonly DropdownOption<V>[];
  value: V;
  /** The button turns blue when `value` isn't this. */
  defaultValue: V;
  onChange: (value: V) => void;
  testId?: string;
}

/** Any button in the filter row. */
export const FILTER_BUTTON_CLASS =
  "flex min-h-11 max-w-full cursor-pointer items-center gap-2 rounded-lg border border-[var(--look-edge)] bg-[var(--look-panel)] px-3 py-1.5 max-mobile:gap-1.5 max-mobile:px-2.5 text-start shadow-[var(--look-raise-small)]";

/** A filter that's narrowing the list. */
export const FILTER_SET_CLASS = "border-[var(--look-accent)] bg-[var(--look-accent-bg)]";

const ITEM_CLASS =
  "grid min-h-10 cursor-pointer grid-cols-[20px_minmax(0,1fr)_auto] items-center gap-2.5 rounded-md px-2.5 py-1.5 outline-none data-[disabled]:cursor-default data-[disabled]:text-[var(--look-ink-off)] data-[highlighted]:bg-[var(--look-hover)]";

/** How many picks the button names before it only counts them. */
const NAMED_PICKS = 2;

/** A dropdown with one option picked, for filtering, sorting or going to something in a list. */
export function Dropdown<V extends string>({
  label,
  options,
  value,
  defaultValue,
  onChange,
  testId,
}: DropdownProps<V>) {
  const picked = options.find((option) => option.value === value);
  return (
    <DropdownFrame label={label} summary={picked?.text} changed={value !== defaultValue} testId={testId}>
      {/* Radix types the picked value as `string`; every item's value comes from `options`. */}
      <DropdownMenu.RadioGroup value={value} onValueChange={(next) => onChange(next as V)}>
        {options.map((option) => (
          <DropdownMenu.RadioItem
            key={option.value}
            value={option.value}
            disabled={option.count === 0 && option.value !== value}
            className={ITEM_CLASS}
          >
            <OptionContent option={option} />
          </DropdownMenu.RadioItem>
        ))}
      </DropdownMenu.RadioGroup>
    </DropdownFrame>
  );
}

interface MultiDropdownProps<V extends string> {
  label: string;
  options: readonly DropdownOption<V>[];
  /** What's picked. None picked means no filter, and the button says "All". */
  values: readonly V[];
  onChange: (values: V[]) => void;
  /** What the button counts when too many are picked to name, as in "3 levels". */
  noun: string;
  testId?: string;
}

/** A dropdown that filters by any number of options. It stays open while picking. */
export function MultiDropdown<V extends string>({
  label,
  options,
  values,
  onChange,
  noun,
  testId,
}: MultiDropdownProps<V>) {
  const texts = options.filter((option) => values.includes(option.value)).map((option) => option.text);
  const summary = texts.length > NAMED_PICKS ? `${texts.length} ${noun}` : texts.join(", ") || "All";
  // Rebuilt from `options`, so the picks come out in the order the menu lists them.
  const toggle = (value: V, checked: boolean) =>
    onChange(
      options.map((option) => option.value).filter((other) => (other === value ? checked : values.includes(other))),
    );

  return (
    <DropdownFrame label={label} summary={summary} changed={values.length > 0} testId={testId}>
      {options.map((option) => {
        const checked = values.includes(option.value);
        return (
          <DropdownMenu.CheckboxItem
            key={option.value}
            checked={checked}
            disabled={option.count === 0 && !checked}
            onCheckedChange={(next) => toggle(option.value, next === true)}
            // Picking a second option shouldn't mean opening the menu again.
            onSelect={(event) => event.preventDefault()}
            className={ITEM_CLASS}
          >
            <OptionContent option={option} />
          </DropdownMenu.CheckboxItem>
        );
      })}
    </DropdownFrame>
  );
}

/** The button and the menu under it. */
function DropdownFrame({
  label,
  summary,
  changed,
  testId,
  children,
}: {
  label: string;
  summary: string | undefined;
  /** Whether the choice isn't the default, which turns the button blue. */
  changed: boolean;
  testId?: string;
  children: ReactNode;
}) {
  return (
    <DropdownMenu.Root modal={false}>
      <DropdownMenu.Trigger className={cn(FILTER_BUTTON_CLASS, changed && FILTER_SET_CLASS)} data-testid={testId}>
        <span>
          {label}
          {/* Nothing picked, in a dropdown that only goes somewhere, leaves the label alone. */}
          {summary !== undefined && (
            <>
              : <b className="font-semibold">{summary}</b>
            </>
          )}
        </span>
        <ChevronDown size={14} className="shrink-0 text-[var(--look-ink-dim)]" aria-hidden="true" />
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="start"
          sideOffset={6}
          data-look="new"
          className="z-[var(--z-popup-layer)] max-h-[440px] min-w-[250px] overflow-y-auto rounded-[10px] border border-[var(--look-edge)] bg-[var(--look-panel)] p-1.5 shadow-[var(--look-raise)]"
        >
          {children}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

function OptionContent<V extends string>({ option }: { option: DropdownOption<V> }) {
  return (
    <>
      <span className="grid size-[18px] place-items-center">
        <DropdownMenu.ItemIndicator>
          <Check size={18} className="text-[var(--look-accent)]" aria-hidden="true" />
        </DropdownMenu.ItemIndicator>
      </span>
      <span>{option.text}</span>
      <span className="text-sm tabular-nums opacity-80">{option.count}</span>
    </>
  );
}
