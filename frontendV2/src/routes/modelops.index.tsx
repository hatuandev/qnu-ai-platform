import { createFileRoute } from "@tanstack/react-router";
import { ProviderGridView } from "@/components/modelops/provider-grid-view";

export const Route = createFileRoute("/modelops/")({
  component: ModelOpsChatProvidersPage,
});

function ModelOpsChatProvidersPage() {
  return <ProviderGridView section="chat" />;
}
