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
import { RELOAD_ALL_CONFIRM } from "@/utils/constants";
import { reloadAllWithToast } from "@/utils/reload";

import { IconRefresh } from "./icons";

/** Loads edited code and config and restarts every app, after a confirmation. */
export function ReloadAllButton({ className }: { className?: string }) {
  const { loading, run } = useAsyncAction();
  const [confirming, setConfirming] = useState(false);

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className={className}
        disabled={loading}
        onClick={() => setConfirming(true)}
        data-testid="btn-reload-all"
      >
        <IconRefresh /> {loading ? "Reloading…" : "Reload all"}
      </Button>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{RELOAD_ALL_CONFIRM.title}</AlertDialogTitle>
            <AlertDialogDescription>{RELOAD_ALL_CONFIRM.body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction data-testid="confirm-reload-all" onClick={() => void run(reloadAllWithToast)}>
              {RELOAD_ALL_CONFIRM.label}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
