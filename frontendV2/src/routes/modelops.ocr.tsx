import { createFileRoute } from "@tanstack/react-router";
import { ProviderGridView } from "@/components/modelops/provider-grid-view";

export const Route = createFileRoute("/modelops/ocr")({
  component: ModelOpsOcrPage,
});

function ModelOpsOcrPage() {
  return <ProviderGridView section="ocr" />;
}
