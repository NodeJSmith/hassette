import { Check, ChevronDown } from "lucide-react";
import { DropdownMenu } from "radix-ui";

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

const TRIGGER_CLASS =
  "flex min-h-11 max-w-full cursor-pointer items-center gap-2 rounded-lg border border-[var(--look-edge)] bg-[var(--look-panel)] px-3 py-1.5 max-mobile:gap-1.5 max-mobile:px-2.5 text-start shadow-[var(--look-raise-small)]";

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
    <DropdownMenu.Root modal={false}>
      <DropdownMenu.Trigger
        className={cn(
          TRIGGER_CLASS,
          value !== defaultValue && "border-[var(--look-accent)] bg-[var(--look-accent-bg)]",
        )}
        data-testid={testId}
      >
        <span>
          {label}: <b className="font-semibold">{picked?.text}</b>
        </span>
        <ChevronDown size={14} className="shrink-0 text-[var(--look-ink-dim)]" aria-hidden="true" />
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="start"
          sideOffset={6}
          data-look="new"
          className="z-[var(--z-drawer-layer)] max-h-[440px] min-w-[250px] overflow-y-auto rounded-[10px] border border-[var(--look-edge)] bg-[var(--look-panel)] p-1.5 shadow-[var(--look-raise)]"
        >
          {/* Radix types the picked value as `string`; every item's value comes from `options`. */}
          <DropdownMenu.RadioGroup value={value} onValueChange={(next) => onChange(next as V)}>
            {options.map((option) => (
              <DropdownMenu.RadioItem
                key={option.value}
                value={option.value}
                disabled={option.count === 0 && option.value !== value}
                className="grid min-h-10 cursor-pointer grid-cols-[20px_minmax(0,1fr)_auto] items-center gap-2.5 rounded-md px-2.5 py-1.5 outline-none data-[disabled]:cursor-default data-[disabled]:text-[var(--look-ink-off)] data-[highlighted]:bg-[var(--look-hover)]"
              >
                <span className="grid size-[18px] place-items-center">
                  <DropdownMenu.ItemIndicator>
                    <Check size={18} className="text-[var(--look-accent)]" aria-hidden="true" />
                  </DropdownMenu.ItemIndicator>
                </span>
                <span>{option.text}</span>
                <span className="text-sm tabular-nums opacity-80">{option.count}</span>
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
