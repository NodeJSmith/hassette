import { type FormEvent, useState } from "react";

import { formErrorMessage } from "../api/client";
import { useAsyncAction } from "./use-async-action";

/** `useAsyncAction` for a form: checks it before sending, and words a failure for the form to show. */
export function useFormSubmit() {
  const { loading, error, run } = useAsyncAction(formErrorMessage);
  const [problem, setProblem] = useState<string | null>(null);

  /**
   * Handles a form's submit event. `found` is what's wrong with the form before anything is sent, if anything.
   */
  const submit = async (event: FormEvent, send: () => Promise<unknown>, found: string | null = null) => {
    event.preventDefault();
    if (loading) return;
    setProblem(found);
    if (found !== null) return;
    await run(send);
  };

  return { submitting: loading, error: problem ?? error, submit };
}
