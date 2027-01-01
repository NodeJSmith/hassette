import { type ComponentProps, useId } from "react";

import { cn } from "@/lib/utils";

const INPUT_CLASS =
  "w-full rounded-md border border-[var(--look-edge)] bg-[var(--look-page)] px-3 py-2 text-base text-[var(--look-ink)] outline-none transition-colors focus-visible:border-[var(--look-accent)] focus-visible:ring-2 focus-visible:ring-[var(--look-accent-bg)]";

interface FormFieldProps extends Omit<ComponentProps<"input">, "onChange" | "value"> {
  label: string;
  value: string;
  onChange: (value: string) => void;
  /** A line under the field, such as what it accepts. */
  hint?: string;
  "data-testid"?: string;
}

/** A labelled text field in a form. Required unless told otherwise. */
export function FormField({ label, value, onChange, hint, className, required = true, ...input }: FormFieldProps) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium text-[var(--look-ink-detail)]">
        {label}
      </label>
      <input
        {...input}
        id={id}
        className={cn(INPUT_CLASS, className)}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        required={required}
        aria-describedby={hint ? `${id}-hint` : undefined}
      />
      {hint && (
        <p id={`${id}-hint`} className="m-0 text-sm text-[var(--look-ink-dim)]">
          {hint}
        </p>
      )}
    </div>
  );
}

/** Settings for a username field: a phone's keyboard would otherwise capitalize it. */
export const USERNAME_INPUT = {
  autoComplete: "username",
  autoCapitalize: "none",
  autoCorrect: "off",
  spellCheck: false,
  maxLength: 100, // `MAX_USERNAME_LENGTH` in `hassette_wire`
} as const;
