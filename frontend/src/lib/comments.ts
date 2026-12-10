// Comments API client: types that mirror the comment schemas, commentsApi calls, and helpers for
// the mention format. The server stores a mention in the body as @[<user id>]; people see "@Name".

import { api } from "@/lib/api";

export interface CommentPerson {
  user_id: string;
  full_name: string;
}

export interface Comment {
  id: string;
  /** Null once the author's account is deleted. */
  author: CommentPerson | null;
  body: string;
  /** Mentioned people still in the workspace. Any other @[id] in the body is a former member. */
  mentions: CommentPerson[];
  created_at: string;
  edited_at: string | null;
  /** Only decide what to show; the server checks every change. */
  can_edit: boolean;
  can_delete: boolean;
}

function commentsPath(ws: string, projectId: string, taskId: string): string {
  return `/workspaces/${ws}/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/comments`;
}

function commentPath(ws: string, projectId: string, taskId: string, id: string): string {
  return `${commentsPath(ws, projectId, taskId)}/${encodeURIComponent(id)}`;
}

export const commentsApi = {
  /** Oldest first, without deleted comments. */
  list: (ws: string, projectId: string, taskId: string) => api.get<Comment[]>(commentsPath(ws, projectId, taskId)),
  create: (ws: string, projectId: string, taskId: string, body: string) =>
    api.post<Comment>(commentsPath(ws, projectId, taskId), { body }),
  /** Only the author can edit. */
  update: (ws: string, projectId: string, taskId: string, id: string, body: string) =>
    api.patch<Comment>(commentPath(ws, projectId, taskId, id), { body }),
  /** The author, an admin or one of the project's managers. */
  remove: (ws: string, projectId: string, taskId: string, id: string) =>
    api.delete(commentPath(ws, projectId, taskId, id)),
};

// ---- mentions ----

/** Must match `MENTION` in backend/app/comments/service.py. */
const MENTION = /@\[([0-9a-fA-F-]{36})\]/g;
export const FORMER_MEMBER = "former member";

export type BodyPart = { text: string } | { mention: string; userId: string };

/** The body split into text and mentions, with each mention's name, for showing it. */
export function renderBody(body: string, mentions: readonly CommentPerson[]): BodyPart[] {
  const names = new Map(mentions.map((m) => [m.user_id.toLowerCase(), m.full_name]));
  const parts: BodyPart[] = [];
  let last = 0;
  for (const match of body.matchAll(MENTION)) {
    if (match.index > last) parts.push({ text: body.slice(last, match.index) });
    const userId = match[1].toLowerCase();
    parts.push({ mention: names.get(userId) ?? FORMER_MEMBER, userId });
    last = match.index + match[0].length;
  }
  if (last < body.length) parts.push({ text: body.slice(last) });
  return parts;
}

// ---- drafts: what people type ----

/** A mention chosen in the picker. It covers `@` plus the name, starting at `start`. */
export interface MentionPick extends CommentPerson {
  start: number;
}

/**
 * The text in a comment box, plus where its mentions are. Positions are kept instead of
 * matching names later, because two people can have the same name.
 */
export interface Draft {
  text: string;
  picks: MentionPick[];
}

export const EMPTY_DRAFT: Draft = { text: "", picks: [] };

function pickEnd(pick: MentionPick): number {
  return pick.start + 1 + pick.full_name.length;
}

/** A saved body as people see it in the box. A former member stays plain text. */
export function draftFromBody(body: string, mentions: readonly CommentPerson[]): Draft {
  const picks: MentionPick[] = [];
  let text = "";
  for (const part of renderBody(body, mentions)) {
    if ("text" in part) {
      text += part.text;
    } else if (part.mention === FORMER_MEMBER) {
      text += `@${FORMER_MEMBER}`;
    } else {
      picks.push({ user_id: part.userId, full_name: part.mention, start: text.length });
      text += `@${part.mention}`;
    }
  }
  return { text, picks };
}

/** What the server stores: each picked "@Name" becomes @[id]. */
export function bodyFromDraft(draft: Draft): string {
  let body = draft.text;
  for (const pick of [...draft.picks].sort((a, b) => b.start - a.start)) {
    body = `${body.slice(0, pick.start)}@[${pick.user_id}]${body.slice(pickEnd(pick))}`;
  }
  return body;
}

/**
 * The draft after the text changed to `text`. Mentions after the change move with it; one the
 * change cuts into becomes plain text, so a half-deleted name never mentions anyone.
 */
export function editDraft(draft: Draft, text: string): Draft {
  const old = draft.text;
  const shortest = Math.min(old.length, text.length);
  let prefix = 0;
  while (prefix < shortest && old[prefix] === text[prefix]) prefix++;
  let suffix = 0;
  while (suffix < shortest - prefix && old[old.length - 1 - suffix] === text[text.length - 1 - suffix]) suffix++;
  const changedEnd = old.length - suffix; // the changed part of the old text is [prefix, changedEnd)
  const shift = text.length - old.length;
  const picks = draft.picks.flatMap((pick) => {
    if (pickEnd(pick) <= prefix) return [pick];
    if (pick.start >= changedEnd) return [{ ...pick, start: pick.start + shift }];
    return [];
  });
  return { text, picks };
}

/** Replace the "@query" typed from `at` to `caret` with "@Name ". Returns where the caret goes. */
export function insertMention(
  draft: Draft,
  at: number,
  caret: number,
  person: CommentPerson,
): { draft: Draft; caret: number } {
  const inserted = `@${person.full_name} `;
  const edited = editDraft(draft, draft.text.slice(0, at) + inserted + draft.text.slice(caret));
  const pick = { user_id: person.user_id, full_name: person.full_name, start: at };
  return { draft: { ...edited, picks: [...edited.picks, pick] }, caret: at + inserted.length };
}

/**
 * The "@query" just before the caret, if the picker should open: an @ at the start or after a
 * space or bracket, not part of a chosen mention, with no new line in between.
 */
export function mentionQuery(draft: Draft, caret: number): { at: number; query: string } | null {
  const before = draft.text.slice(0, caret);
  const match = /(?:^|[\s(])@([^@\n]{0,40})$/.exec(before);
  if (!match) return null;
  const at = caret - match[1].length - 1;
  if (draft.picks.some((pick) => pick.start <= at && at < pickEnd(pick))) return null;
  return { at, query: match[1] };
}
