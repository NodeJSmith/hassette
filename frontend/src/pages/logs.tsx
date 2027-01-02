import { LazyLogView } from "@/components/logs/lazy-log-view";
import { NewLookPage, PageTitle } from "@/components/new-look/new-look-page";
import { useDocumentTitle } from "@/hooks/use-document-title";

export function LogsPage() {
  useDocumentTitle("Logs");
  return (
    <NewLookPage testId="logs-page">
      <PageTitle title="Logs" />
      <LazyLogView />
    </NewLookPage>
  );
}
