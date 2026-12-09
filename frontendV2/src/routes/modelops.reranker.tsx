import { createFileRoute } from "@tanstack/react-router";
import { ProviderGridView } from "@/components/modelops/provider-grid-view";

export const Route = createFileRoute("/modelops/reranker")({
  component: ModelOpsRerankerPage,
});

function ModelOpsRerankerPage() {
  return <ProviderGridView section="rerank" />;
}
