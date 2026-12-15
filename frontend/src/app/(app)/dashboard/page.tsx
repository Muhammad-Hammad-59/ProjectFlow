// Workspace dashboard: your open tasks, and progress, overdue tasks and the plan of every active
// project you can see.

import { PageHeader } from "@/components/page-header";
import { WorkspaceDashboard } from "@/components/workspace-dashboard";

export default function DashboardPage() {
  return (
    <>
      <PageHeader title="Dashboard" description="Your tasks, and how your active projects are doing." />
      <WorkspaceDashboard />
    </>
  );
}
