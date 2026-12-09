import { createFileRoute, Outlet } from "@tanstack/react-router";

export const Route = createFileRoute("/modelops")({
  component: ModelOpsLayout,
});

function ModelOpsLayout() {
  return <Outlet />;
}
