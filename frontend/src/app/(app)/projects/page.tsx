"use client";

// Projects page: admins see every project, and everyone else sees only the ones they're
// assigned to. Only admins can create one.

import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useLayoutEffect, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { PageHeader } from "@/components/page-header";
import { ProjectFormDialog } from "@/components/project-form-dialog";
import { ProjectList } from "@/components/project-list";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useWorkspace } from "@/lib/auth";
import type { Project } from "@/lib/projects";

type Tab = "active" | "archived";

export default function ProjectsPage() {
  const router = useRouter();
  const ws = useWorkspace();
  const isAdmin = ws.role === "admin";
  const [tab, setTab] = useState<Tab>("active");
  const [dialog, setDialog] = useState({ key: 0, open: false });

  // Next.js keeps this page's state when it hides it. Close the dialog, so it isn't
  // still open when the user comes back. The new key also drops a save still in progress.
  useLayoutEffect(() => () => setDialog((d) => ({ key: d.key + 1, open: false })), []);

  const newProject = isAdmin && (
    <Button onClick={() => setDialog((d) => ({ key: d.key + 1, open: true }))}>
      <Plus />
      New project
    </Button>
  );

  function handleCreated(project: Project) {
    setDialog((d) => ({ ...d, open: false }));
    setTab("active"); // so the new project is in the list when they come back
    router.push(`/projects/${project.id}/board`);
  }

  return (
    <>
      <Tabs value={tab} onValueChange={(value) => setTab(value as Tab)} className="gap-6">
        <PageHeader
          title="Projects"
          description={isAdmin ? `All projects in ${ws.name}.` : "Projects you're assigned to."}
          actions={newProject}
          tabs={
            <TabsList aria-label="Projects">
              <TabsTrigger value="active">Active</TabsTrigger>
              <TabsTrigger value="archived">Archived</TabsTrigger>
            </TabsList>
          }
        />
        <TabsContent value="active">
          <ProjectList
            key={`${ws.id}:active`}
            workspaceId={ws.id}
            archived={false}
            empty={
              <EmptyState
                text={
                  isAdmin ? "No projects yet." : "No projects yet. Ask an admin or project manager to add you to one."
                }
              >
                {newProject}
              </EmptyState>
            }
          />
        </TabsContent>
        <TabsContent value="archived">
          <ProjectList
            key={`${ws.id}:archived`}
            workspaceId={ws.id}
            archived
            empty={<EmptyState text="No archived projects." />}
          />
        </TabsContent>
      </Tabs>

      {isAdmin && (
        <ProjectFormDialog
          key={dialog.key}
          open={dialog.open}
          onOpenChange={(open) => setDialog((d) => ({ ...d, open }))}
          workspaceId={ws.id}
          onSaved={handleCreated}
        />
      )}
    </>
  );
}
