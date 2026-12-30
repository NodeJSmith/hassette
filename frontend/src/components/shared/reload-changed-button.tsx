import { Button } from "@/components/ui/button";
import { useAsyncAction } from "@/hooks/use-async-action";
import { reloadChangedWithToast } from "@/utils/reload";

import { IconRefresh } from "./icons";

/** Loads edited code and config and restarts the apps they affect. Doesn't ask first, as a file save doesn't. */
export function ReloadChangedButton({ className }: { className?: string }) {
  const { loading, run } = useAsyncAction();

  return (
    <Button
      variant="outline"
      size="sm"
      className={className}
      disabled={loading}
      onClick={() => void run(reloadChangedWithToast)}
      data-testid="btn-reload-changed"
    >
      <IconRefresh /> {loading ? "Reloading…" : "Reload changed"}
    </Button>
  );
}
