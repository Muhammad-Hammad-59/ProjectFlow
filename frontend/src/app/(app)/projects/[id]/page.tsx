"use client";

// Project Overview: the project's dashboard, then its description, dates and people.

import { ProjectDashboard } from "@/components/project-dashboard";
import { ProjectDates } from "@/components/project-dates";
import { ProjectPeople } from "@/components/project-people";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useProject } from "@/lib/project-context";

export default function ProjectOverviewPage() {
  const { project } = useProject();
  return (
    <div className="flex max-w-5xl flex-col gap-6">
      <ProjectDashboard />
      <div className="grid items-start gap-6 lg:grid-cols-[1.6fr_1fr]">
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

          <OverviewCard title="People">
            <ProjectPeople />
          </OverviewCard>
        </div>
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
