"use client";

// A comment box with an @ picker. Typing @ and the start of a name lists the people who can see
// the project; Up, Down, Enter (or Tab) and Escape work as in other pickers. The box shows
// "@Sara Khan", and the draft remembers who was picked, so `bodyFromDraft()` can send @[id].

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { Avatar } from "@/components/ui/avatar-stack";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { insertMention, mentionQuery, editDraft, type CommentPerson, type Draft } from "@/lib/comments";
import { useProject } from "@/lib/project-context";
import { personDetail, teamApi, type Member } from "@/lib/team";
import { cn, stripAccents } from "@/lib/utils";

const MAX_SHOWN = 8;

export interface MentionPerson extends CommentPerson {
  /** Tells apart people with the same name, or null. */
  detail: string | null;
}

// ---- who can be mentioned ----

/**
 * Everyone who can see the project: admins, and everyone with a project role, viewers too.
 * The member list is needed for admins and to tell apart people with the same name. If it
 * fails, `people` stays null and the box works without the picker.
 */
export function useMentionPeople(): { people: MentionPerson[] | null; error: string | null; retry: () => void } {
  const ws = useWorkspace();
  const { project } = useProject();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let outdated = false;
    teamApi.members(ws.id).then(
      (list) => {
        if (outdated) return;
        setMembers(list);
        setError(null);
      },
      (err) => {
        if (!outdated) setError(errorMessage(err));
      },
    );
    return () => {
      outdated = true;
    };
  }, [ws.id, attempt]);

  const retry = () => setAttempt((n) => n + 1);
  if (!members) return { people: null, error, retry };
  const byId = new Map(members.map((m) => [m.user_id, m]));
  const seen = new Set<string>();
  const people = [...members.filter((m) => m.role === "admin"), ...project.people]
    // Someone who just left the workspace may still be in an older copy of the project.
    .filter((p) => byId.has(p.user_id) && !seen.has(p.user_id) && seen.add(p.user_id))
    .map((p) => ({
      user_id: p.user_id,
      full_name: p.full_name,
      detail: personDetail(byId, p.user_id, project.my_role === "admin"),
    }))
    .sort((a, b) => a.full_name.localeCompare(b.full_name));
  return { people, error: null, retry };
}

function simplify(text: string): string {
  return stripAccents(text).toLowerCase();
}

/** People whose name, or any word of it, starts with what was typed after the @. */
function matching(people: readonly MentionPerson[], query: string): MentionPerson[] {
  const typed = simplify(query.trimStart());
  return people
    .filter((p) => {
      const name = simplify(p.full_name);
      return name.startsWith(typed) || name.split(/\s+/).some((word) => word.startsWith(typed));
    })
    .slice(0, MAX_SHOWN);
}

// ---- the box ----

type TextareaProps = Omit<React.ComponentProps<"textarea">, "value" | "onChange" | "role">;

export function MentionInput({
  value,
  onChange,
  people,
  onKeyDown,
  onBlur,
  className,
  ...props
}: TextareaProps & {
  value: Draft;
  onChange: (draft: Draft) => void;
  /** Null while loading or if loading failed: the box then works without the picker. */
  people: readonly MentionPerson[] | null;
}) {
  const listId = useId();
  const box = useRef<HTMLTextAreaElement>(null);
  const [caret, setCaret] = useState<number | null>(null); // null when not focused or text is selected
  const [active, setActive] = useState(0);
  const [dismissed, setDismissed] = useState<number | null>(null); // the @ closed with Escape
  const moveCaretTo = useRef<number | null>(null);

  const found = caret === null ? null : mentionQuery(value, caret);
  // Forget a closed picker once its @ is gone, so a new @ in the same place opens it again.
  if (dismissed !== null && found?.at !== dismissed) setDismissed(null);
  const matches = found && people ? matching(people, found.query) : [];
  const open = found !== null && matches.length > 0 && dismissed !== found.at;
  const current = Math.min(active, matches.length - 1);

  // After a pick, put the caret after the inserted name.
  useLayoutEffect(() => {
    if (moveCaretTo.current === null) return;
    box.current?.setSelectionRange(moveCaretTo.current, moveCaretTo.current);
    moveCaretTo.current = null;
  });

  // Keep the highlighted person in view when the list scrolls.
  useEffect(() => {
    if (open) document.getElementById(`${listId}-${current}`)?.scrollIntoView({ block: "nearest" });
  }, [open, current, listId]);

  function track(el: HTMLTextAreaElement) {
    setCaret(el.selectionStart === el.selectionEnd ? el.selectionStart : null);
  }

  function choose(person: MentionPerson) {
    if (!found || caret === null) return;
    const result = insertMention(value, found.at, caret, person);
    moveCaretTo.current = result.caret;
    setCaret(result.caret);
    setActive(0);
    onChange(result.draft);
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (open && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (step) {
        e.preventDefault();
        setActive((current + step + matches.length) % matches.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        choose(matches[current]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation(); // close the picker, not the edit or the panel
        setDismissed(found!.at);
        return;
      }
    }
    onKeyDown?.(e);
  }

  return (
    <div className="relative">
      <Textarea
        {...props}
        ref={box}
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? `${listId}-${current}` : undefined}
        className={className}
        value={value.text}
        onChange={(e) => {
          setActive(0);
          onChange(editDraft(value, e.target.value));
          track(e.target);
        }}
        onSelect={(e) => track(e.currentTarget)}
        onFocus={(e) => track(e.currentTarget)}
        onBlur={(e) => {
          setCaret(null);
          onBlur?.(e);
        }}
        onKeyDown={handleKeyDown}
      />
      {open && (
        <ul
          id={listId}
          role="listbox"
          aria-label="People to mention"
          className="absolute inset-x-0 top-full z-10 mt-1 max-h-64 overflow-y-auto rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-md"
        >
          {matches.map((person, i) => (
            <li
              key={person.user_id}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === current}
              // Keep focus in the box, so the caret and the query stay where they are.
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => choose(person)}
              onMouseMove={() => i !== current && setActive(i)}
              className={cn(
                "flex min-w-0 cursor-pointer items-center gap-2 rounded-md px-2 py-1.5",
                i === current && "bg-accent text-accent-foreground",
              )}
            >
              {/* Hidden from screen readers, which would read the name twice. */}
              <span aria-hidden="true" className="contents">
                <Avatar name={person.full_name} size="sm" />
              </span>
              <span className="flex min-w-0 flex-col">
                <span className="truncate">{person.full_name}</span>
                {person.detail && <span className="truncate text-xs text-muted-foreground">{person.detail}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
