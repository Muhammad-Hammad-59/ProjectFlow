"use client";

// The Comments section of the task panel: the list, a box to add one with an @ picker, editing
// your own in place, and deleting with a question first. It works on its own: comments never change the task's
// `version`, so they stay usable while the task form has unsaved changes.

import { Pencil, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import type { ConfirmRequest } from "@/components/confirm-dialog";
import { InlineConfirm } from "@/components/inline-confirm";
import { LoadError } from "@/components/load-error";
import { MentionInput, useMentionPeople } from "@/components/mention-input";
import { Avatar } from "@/components/ui/avatar-stack";
import { Button } from "@/components/ui/button";
import { FormAlert } from "@/components/ui/form";
import { ApiError, errorMessage } from "@/lib/api";
import { useAuth, useWorkspace } from "@/lib/auth";
import {
  EMPTY_DRAFT,
  bodyFromDraft,
  commentsApi,
  draftFromBody,
  renderBody,
  type Comment,
  type Draft,
} from "@/lib/comments";
import { useProject } from "@/lib/project-context";
import { canEditTasks, type Task } from "@/lib/tasks";
import { fullDateTime, timeAgo } from "@/lib/utils";

const MAX_LENGTH = 10000;
// The server says no with these when something changed since the comments loaded.
const OUT_OF_DATE = [403, 404, 409];

export interface TaskCommentsProps {
  task: Task;
  /** A change was refused. Reload the tasks and project, which may be out of date too. */
  onRefused: (err: unknown) => void;
  /** Whether there is unsent text, so the panel can ask before closing. */
  onDraftChange: (hasDraft: boolean) => void;
}

interface Editing {
  id: string;
  original: string; // the saved body when editing started
  draft: Draft;
}

export function TaskComments({ task, onRefused, onDraftChange }: TaskCommentsProps) {
  const ws = useWorkspace();
  const { user } = useAuth();
  const { project } = useProject();
  const editable = canEditTasks(project);
  const mentionable = useMentionPeople();

  const [comments, setComments] = useState<Comment[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [pending, setPending] = useState<string | null>(null); // "new", or the comment's id
  const [error, setError] = useState<{ title: string; body: string } | null>(null);
  const [ask, setAsk] = useState<ConfirmRequest | null>(null);
  const [done, setDone] = useState(""); // read out by screen readers

  // ---- loading ----

  // Changes whenever older responses become outdated, so they can be ignored.
  const latest = useRef(0);
  const load = useCallback(() => {
    const request = ++latest.current;
    return commentsApi.list(ws.id, project.id, task.id).then(
      (loaded) => {
        if (request !== latest.current) return;
        setComments(loaded);
        setLoadError(null);
      },
      (err: unknown) => {
        if (request !== latest.current) return;
        setLoadError(errorMessage(err));
      },
    );
  }, [ws.id, project.id, task.id]);

  useEffect(() => {
    load();
    return () => {
      latest.current += 1; // a response arriving after this is outdated
    };
  }, [load]);

  const editedBody = editing ? bodyFromDraft(editing.draft).trim() : null;
  const hasDraft = draft.text.trim() !== "" || (editing !== null && editedBody !== editing.original);
  useEffect(() => onDraftChange(hasDraft), [hasDraft, onDraftChange]);
  useEffect(() => () => onDraftChange(false), [onDraftChange]);

  // ---- changes ----

  /** Runs one change. Afterwards, loads the list again: others may have commented meanwhile. */
  async function change(id: string, run: () => Promise<void>, message: string, failTitle: string) {
    setPending(id);
    setError(null);
    setDone("");
    try {
      await run();
      setDone(message);
    } catch (err) {
      setError({ title: failTitle, body: errorMessage(err) });
      // Lost access shows "Project not found" there, as everywhere else.
      if (err instanceof ApiError && OUT_OF_DATE.includes(err.status)) onRefused(err);
    } finally {
      setPending(null);
      load();
    }
  }

  function send(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const body = bodyFromDraft(draft).trim(); // picked "@Name" becomes @[id]
    if (!body || pending) return;
    change(
      "new",
      async () => {
        const created = await commentsApi.create(ws.id, project.id, task.id, body);
        setComments((current) => [...(current ?? []), created]);
        setDraft(EMPTY_DRAFT); // only after it was saved, so a failed send keeps the text
      },
      "Your comment was added.",
      "Couldn't add your comment",
    );
  }

  function startEdit(comment: Comment) {
    setError(null);
    setEditing({ id: comment.id, original: comment.body, draft: draftFromBody(comment.body, comment.mentions) });
  }

  function saveEdit(comment: Comment) {
    if (!editing || pending) return;
    if (!editedBody) {
      setError({ title: "Write something, or delete the comment instead.", body: "" });
      return;
    }
    change(
      comment.id,
      async () => {
        // A former member stays plain text: they can't be mentioned again.
        const saved = await commentsApi.update(ws.id, project.id, task.id, comment.id, editedBody);
        setComments((current) => current?.map((c) => (c.id === saved.id ? saved : c)) ?? null);
        setEditing(null);
      },
      "Your comment was saved.",
      "Couldn't save your comment",
    );
  }

  function askDelete(comment: Comment) {
    setError(null);
    const own = comment.author?.user_id === user.id;
    setAsk({
      title: "Delete this comment?",
      body: own ? "Your comment will be deleted." : `${comment.author?.full_name ?? "This person"}'s comment will be deleted.`,
      confirmLabel: "Delete",
      destructive: true,
      run: () =>
        change(
          comment.id,
          async () => {
            await commentsApi.remove(ws.id, project.id, task.id, comment.id);
            setComments((current) => current?.filter((c) => c.id !== comment.id) ?? null);
            if (editing?.id === comment.id) setEditing(null);
          },
          "The comment was deleted.",
          "Couldn't delete the comment",
        ),
    });
  }

  // ---- layout ----

  const busy = pending !== null || ask !== null;

  return (
    <section aria-labelledby="tp-comments" className="flex flex-col gap-3 border-t border-border pt-5">
      {/* Focusable, so a mention's notification can open the panel here (PanelFocus "comments"). */}
      <h3 id="tp-comments" tabIndex={-1} className="text-[13px] font-medium outline-none">
        Comments
        {comments && comments.length > 0 && (
          <span className="ml-2 text-xs font-normal text-muted-foreground">{comments.length}</span>
        )}
      </h3>

      {comments === null && !loadError && <p className="text-muted-foreground">Loading comments…</p>}
      {loadError && (
        <LoadError
          title={comments === null ? "Couldn't load the comments" : "Couldn't refresh the comments"}
          body={loadError}
          onRetry={load}
        />
      )}
      {comments?.length === 0 && <p className="text-muted-foreground">No comments yet.</p>}

      {comments && comments.length > 0 && (
        <ol className="flex flex-col gap-4">
          {comments.map((comment) => (
            <li key={comment.id} className="flex min-w-0 gap-3">
              <Avatar name={comment.author?.full_name ?? "?"} size="sm" className="mt-0.5" />
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
                  <span className="text-[13px] font-medium">
                    {comment.author?.full_name ?? <span className="text-muted-foreground">Deleted user</span>}
                  </span>
                  <time dateTime={comment.created_at} title={fullDateTime(comment.created_at)} className="text-muted-foreground">
                    {timeAgo(comment.created_at)}
                  </time>
                  {comment.edited_at && (
                    <span title={`Edited ${fullDateTime(comment.edited_at)}`} className="text-muted-foreground">
                      (edited)
                    </span>
                  )}
                </div>

                {editing?.id === comment.id ? (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      saveEdit(comment);
                    }}
                    className="grid gap-2"
                  >
                    <MentionInput
                      aria-label="Edit your comment"
                      rows={3}
                      maxLength={MAX_LENGTH}
                      autoFocus
                      disabled={busy}
                      people={mentionable.people}
                      value={editing.draft}
                      onChange={(next) => setEditing({ ...editing, draft: next })}
                      onKeyDown={(e) => {
                        if (e.key === "Escape") {
                          e.stopPropagation(); // close the edit, not the panel
                          setEditing(null);
                        }
                      }}
                    />
                    <div className="flex flex-wrap gap-2">
                      <Button type="submit" size="sm" disabled={busy || editedBody === editing.original}>
                        {pending === comment.id ? "Saving…" : "Save"}
                      </Button>
                      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setEditing(null)}>
                        Cancel
                      </Button>
                    </div>
                  </form>
                ) : (
                  <CommentBody comment={comment} />
                )}

                {editable && editing?.id !== comment.id && (comment.can_edit || comment.can_delete) && (
                  <div className="flex gap-1">
                    {comment.can_edit && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={busy || editing !== null}
                        onClick={() => startEdit(comment)}
                        className="text-muted-foreground"
                      >
                        <Pencil data-icon="inline-start" />
                        Edit
                      </Button>
                    )}
                    {comment.can_delete && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={busy}
                        onClick={() => askDelete(comment)}
                        className="text-muted-foreground hover:text-critical"
                      >
                        <Trash2 data-icon="inline-start" />
                        Delete
                      </Button>
                    )}
                  </div>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}

      <div className="grid gap-3 empty:hidden">
        {error && <FormAlert title={error.title} body={error.body || undefined} />}
        {ask && <InlineConfirm request={ask} onClose={() => setAsk(null)} />}
      </div>
      <p role="status" className="sr-only">
        {done}
      </p>

      {editable && (
        <form onSubmit={send} className="grid gap-2">
          <MentionInput
            aria-label="Add a comment"
            aria-describedby="tp-comment-hint"
            placeholder="Add a comment. Type @ to mention someone."
            rows={3}
            maxLength={MAX_LENGTH}
            disabled={pending === "new"}
            people={mentionable.people}
            value={draft}
            onChange={setDraft}
            onKeyDown={(e) => {
              // Ctrl+Enter or ⌘+Enter sends, as in most chat and comment boxes.
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <p id="tp-comment-hint" className="sr-only">
            Type @ and a name to mention someone who can see this project. Press Control and Enter to send.
          </p>
          {mentionable.error && (
            <span className="flex flex-wrap items-center gap-2 text-xs text-critical">
              Couldn&apos;t load people to mention. {mentionable.error}
              <Button type="button" variant="outline" size="xs" onClick={mentionable.retry}>
                Try again
              </Button>
            </span>
          )}
          <Button type="submit" variant="outline" disabled={busy || !draft.text.trim()} className="justify-self-start">
            {pending === "new" ? "Sending…" : "Comment"}
          </Button>
        </form>
      )}
    </section>
  );
}

function CommentBody({ comment }: { comment: Comment }) {
  return (
    <p className="wrap-anywhere whitespace-pre-wrap">
      {renderBody(comment.body, comment.mentions).map((part, i) =>
        "text" in part ? (
          part.text
        ) : (
          <span key={i} className="rounded bg-brand-soft px-0.5 font-medium text-brand-soft-foreground">
            @{part.mention}
          </span>
        ),
      )}
    </p>
  );
}
