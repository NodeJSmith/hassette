import { Link } from "wouter";

import { cn } from "@/lib/utils";

import { appDetailPath } from "../../utils/app-routes";

/** An app's key, linking to its page. */
export function AppLink({ appKey }: { appKey: string }) {
  return (
    <Link
      href={appDetailPath(appKey)}
      className={cn(
        "font-mono text-sm text-primary no-underline",
        "hover:text-[var(--primary-hover)] hover:underline hover:decoration-[var(--primary-hover)]",
      )}
    >
      {appKey}
    </Link>
  );
}
