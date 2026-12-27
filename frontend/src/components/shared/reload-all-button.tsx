import { useState } from "react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { useAsyncAction } from "@/hooks/use-async-action";
import { reloadAllWithToast } from "@/utils/reload-all";

import { IconRefresh } from "./icons";

/** Loads edited code and config and restarts every app, after a confirmation. */
export function ReloadAllButton() {
  const { loading, run } = useAsyncAction();
  const [confirming, setConfirming] = useState(false);

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="ml-auto self-center"
        disabled={loading}
        onClick={() => setConfirming(true)}
        data-testid="btn-reload-all"
      >
        <IconRefresh /> {loading ? "Reloading…" : "Reload all"}
      </Button>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Reload every app?</AlertDialogTitle>
            <AlertDialogDescription>
              Loads edited code and config from disk, then restarts every running or failed app. Apps you stopped stay
              stopped. Hassette stays connected to Home Assistant.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction data-testid="confirm-reload-all" onClick={() => void run(reloadAllWithToast)}>
              Reload all
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
