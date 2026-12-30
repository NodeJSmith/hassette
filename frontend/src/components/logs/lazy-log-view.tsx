import { type ComponentProps, lazy, Suspense } from "react";

import { Spinner } from "@/components/shared/spinner";

// Loaded when first shown, which keeps the log list out of what every page has to download.
const Loaded = lazy(() => import("./log-view").then((module) => ({ default: module.LogView })));

export function LazyLogView(props: ComponentProps<typeof Loaded>) {
  return (
    <Suspense fallback={<Spinner />}>
      <Loaded {...props} />
    </Suspense>
  );
}
