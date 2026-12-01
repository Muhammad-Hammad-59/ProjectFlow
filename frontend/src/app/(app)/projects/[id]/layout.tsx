// Layout for one project's pages. It passes `params` on without awaiting it, so
// Next.js can still prerender this layout.

import { Suspense } from "react";

import { ProjectLoading, ProjectShell } from "@/components/project-shell";

export default function ProjectLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ id: string }>;
}) {
  return (
    <Suspense fallback={<ProjectLoading />}>
      <ProjectShell params={params}>{children}</ProjectShell>
    </Suspense>
  );
}
