import { createFileRoute } from "@tanstack/react-router";
import { ProviderGridView } from "@/components/modelops/provider-grid-view";

export const Route = createFileRoute("/modelops/embedding")({
  component: ModelOpsEmbeddingPage,
});

function ModelOpsEmbeddingPage() {
  return <ProviderGridView section="embedding" />;
}
