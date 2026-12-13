"use client";

// Frame around every page of one project: loads it, then shows its header, tabs and archived notice,
// with Edit, Archive and Restore for people who can manage it.

import { Archive, ArchiveRestore, Pencil } from "lucide-react";
import Link from "next/link";
import { use, useLayoutEffect, useRef, useState } from "react";

import { ConfirmDialog, type ConfirmRequest } from "@/components/confirm-dialog";
import { LateWarning } from "@/components/late-warning";
import { LoadError } from "@/components/load-error";
import { PageHeader } from "@/components/page-header";
import { ProjectFormDialog } from "@/components/project-form-dialog";
import { ProjectViewTabs } from "@/components/project-view-tabs";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { FormAlert } from "@/components/ui/form";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { ProjectProvider, useProject, type ProjectFallbackProps } from "@/lib/project-context";
import { projectsApi } from "@/lib/projects";
import { tasksApi, type Task } from "@/lib/tasks";
import { cn } from "@/lib/utils";

// ---- loading ----

/**
 * Needs <Suspense> around it, because the id in the address isn't known when Next.js prerenders.
 *
 * Takes the layout's `params` instead of calling useParams(). Next.js hides this page when
 * the user leaves, but useParams() follows the current address even then. The id would
 * disappear, and the new `key` below would reset the whole project.
 */
export function ProjectShell({ params, children }: { params: Promise<{ id: string }>; children: React.ReactNode }) {
  const { id } = use(params);
  const ws = useWorkspace();
  return (
    <ProjectProvider key={`${ws.id}:${id}`} workspaceId={ws.id} projectId={id} Fallback={ProjectFallback}>
      <ProjectFrame urlId={id}>{children}</ProjectFrame>
    </ProjectProvider>
  );
}

/** Shown while the project first loads. Also used as the Suspense fallback. */
export function ProjectLoading() {
  return (
    <p role="status" className="text-muted-foreground">
      Loading project…
    </p>
  );
}

function ProjectFallback({ failure, onRetry }: ProjectFallbackProps) {
  if (!failure) return <ProjectLoading />;
  if (failure.notFound) {
    return (
      <>
        <PageHeader
          title="Project not found"
          description="The link may be wrong, or you may not have access to this project."
        />
        <Link href="/projects" className={cn(buttonVariants({ variant: "outline" }), "self-start")}>
          Back to projects
        </Link>
      </>
    );
  }
  return (
    <>
      <PageHeader title="Project" />
      <LoadError title="Couldn't load this project" body={failure.message} onRetry={onRetry} />
    </>
  );
}

// ---- loaded project ----

function ProjectFrame({ urlId, children }: { urlId: string; children: React.ReactNode }) {
  const ws = useWorkspace();
  const { project, failure, setProject, reload } = useProject();
  const canEdit = project.can_manage && project.archived_at === null;
  const [edit, setEdit] = useState({ key: 0, open: false });
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null);
  const [hides, setHides] = useState(0); // how many times this page has been hidden
  const hidden = useRef(0); // the same count, readable inside a check that is still running
  const [checking, setChecking] = useState(false);

  // Next.js keeps this page's state when it hides it. Close the dialogs, so they
  // aren't still open, or showing an old error, when the user comes back.
  useLayoutEffect(
    () => () => {
      setEdit((e) => ({ key: e.key + 1, open: false }));
      setConfirm(null);
      setHides((n) => n + 1);
      hidden.current += 1;
    },
    [],
  );

  /** Warns about unfinished work first, but never blocks archiving. */
  async function askArchive() {
    const hiddenBefore = hidden.current;
    setChecking(true);
    let warning: string;
    try {
      // Load the latest tasks: the ones on screen may be out of date, or not loaded at all.
      warning = unfinishedWarning(await tasksApi.list(ws.id, project.id));
    } catch {
      warning = "Couldn't check for unfinished tasks. ";
    } finally {
      setChecking(false);
    }
    // The user left while it was checking: a dialog appearing later would be a surprise.
    if (hidden.current !== hiddenBefore) return;
    setConfirm({
      title: "Archive this project?",
      body: `${warning}${project.name} will move to Archived and become read-only. You can restore it later.`,
      confirmLabel: "Archive",
      run: async () => setProject(await projectsApi.archive(ws.id, project.id)),
    });
  }

  /** Done here, not in the form, because the form could be replaced before it finishes. */
  async function loadLatest() {
    const latest = await reload();
    if (latest && (latest.archived_at !== null || !latest.can_manage)) {
      setEdit((e) => ({ ...e, open: false }));
    }
    return latest;
  }

  return (
    <>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="min-w-0 wrap-anywhere">{project.name}</span>
            <Badge variant="outline" className="font-mono tracking-normal">
              {project.key}
            </Badge>
          </span>
        }
        actions={
          canEdit && (
            <>
              <Button variant="outline" onClick={() => setEdit((e) => ({ key: e.key + 1, open: true }))}>
                <Pencil />
                Edit
              </Button>
              <Button variant="outline" disabled={checking} onClick={askArchive}>
                <Archive />
                {checking ? "Checking…" : "Archive"}
              </Button>
            </>
          )
        }
        tabs={<ProjectViewTabs urlId={urlId} />}
      />
      {project.archived_at !== null && <ArchivedNotice />}
      <LateWarning project={project} />
      {failure && (
        <LoadError
          title="Couldn't update this page"
          body={`It may be out of date. ${failure.message}`}
          onRetry={reload}
        />
      )}
      {children}

      {/* Always here, even if the user can't edit any more, so closing always works normally. */}
      <ProjectFormDialog
        key={`edit-${edit.key}`}
        open={edit.open}
        onOpenChange={(open) => setEdit((e) => ({ ...e, open }))}
        workspaceId={ws.id}
        edit={{ project, loadLatest }}
        onSaved={(saved, stayOpen) => {
          setProject(saved);
          if (stayOpen) return; // it says the plan changed while the user was deciding
          // Only close the dialog that was saved. The user may have left while it was
          // saving, then come back and opened a new one.
          setEdit((e) => (e.key === edit.key ? { ...e, open: false } : e));
        }}
      />
      <ConfirmDialog key={`confirm-${hides}`} request={confirm} onClose={() => setConfirm(null)} />
    </>
  );
}

/**
 * Counts only tasks without subtasks, so a parent and its subtasks aren't counted twice.
 * Empty when everything is done.
 */
function unfinishedWarning(tasks: readonly Task[]): string {
  const open = tasks.filter((t) => t.subtasks_total === 0 && t.status !== "done").length;
  if (open === 0) return "";
  return open === 1 ? "1 task isn't done. " : `${open} tasks aren't done. `;
}

function ArchivedNotice() {
  const ws = useWorkspace();
  const { project, setProject } = useProject();
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  // Don't show an old error when the page is shown again.
  useLayoutEffect(() => () => setError(null), []);

  async function restore() {
    setError(null);
    setPending(true);
    try {
      // This also removes this notice, because the project is active again.
      setProject(await projectsApi.restore(ws.id, project.id));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <div role="note" className="flex flex-wrap items-center gap-x-4 gap-y-2.5 rounded-lg bg-subtle px-3.5 py-3">
        <span className="flex grow items-center gap-2.5 text-muted-foreground">
          <Archive aria-hidden="true" className="size-4 shrink-0" />
          This project is archived. It&apos;s read-only until it&apos;s restored.
        </span>
        {project.can_manage && (
          <Button variant="outline" disabled={pending} onClick={restore}>
            <ArchiveRestore />
            {pending ? "Restoring…" : "Restore"}
          </Button>
        )}
      </div>
      {error && <FormAlert title="Couldn't restore this project" body={error} />}
    </div>
  );
}
