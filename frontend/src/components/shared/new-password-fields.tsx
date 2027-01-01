import { FormField } from "./form-field";

/** The fewest characters the server accepts (`MIN_PASSWORD_LENGTH` in `hassette_wire`). */
export const MIN_PASSWORD_LENGTH = 8;

export interface NewPassword {
  password: string;
  again: string;
}

export const EMPTY_NEW_PASSWORD: NewPassword = { password: "", again: "" };

/** What's wrong with a new password before it's sent, or null. */
export function newPasswordProblem({ password, again }: NewPassword): string | null {
  if (password.length < MIN_PASSWORD_LENGTH) return `The password needs at least ${MIN_PASSWORD_LENGTH} characters.`;
  return password === again ? null : "The two passwords don't match.";
}

interface NewPasswordFieldsProps {
  /** What the first field is called: "Password", or "New password" when there's an old one. */
  label: string;
  value: NewPassword;
  onChange: (value: NewPassword) => void;
}

/** A new password, typed twice. */
export function NewPasswordFields({ label, value, onChange }: NewPasswordFieldsProps) {
  return (
    <>
      <FormField
        label={label}
        type="password"
        autoComplete="new-password"
        hint={`At least ${MIN_PASSWORD_LENGTH} characters`}
        value={value.password}
        onChange={(password) => onChange({ ...value, password })}
        data-testid="new-password-input"
      />
      <FormField
        label={`${label} again`}
        type="password"
        autoComplete="new-password"
        value={value.again}
        onChange={(again) => onChange({ ...value, again })}
        data-testid="new-password-again-input"
      />
    </>
  );
}
