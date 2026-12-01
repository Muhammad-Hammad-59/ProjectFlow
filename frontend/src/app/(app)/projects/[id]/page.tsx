"use client";

// Project Overview: description, dates and managers.

import { ProjectDates } from "@/components/project-dates";
import { ProjectManagers } from "@/components/project-managers";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useProject } from "@/lib/project-context";

export default function ProjectOverviewPage() {
  const { project } = useProject();
  return (
    <div className="grid max-w-5xl items-start gap-6 lg:grid-cols-[1.6fr_1fr]">
      <OverviewCard title="Description">
        {project.description ? (
          <p className="wrap-anywhere whitespace-pre-wrap">{project.description}</p>
        ) : (
          <p className="text-muted-foreground">No description.</p>
        )}
      </OverviewCard>

      <div className="grid gap-6">
        <OverviewCard title="Dates">
          <ProjectDates project={project} className="gap-2" />
        </OverviewCard>

        <OverviewCard title="Managers">
          <ProjectManagers />
        </OverviewCard>
      </div>
    </div>
  );
}

function OverviewCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>{title}</h2>
        </CardTitle>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}
