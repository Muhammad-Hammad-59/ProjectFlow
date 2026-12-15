"use client";

// A list of changes, newest first: who, what and when, one entry per change. Dates that moved
// because of it fold into "Moved N tasks", which opens to show each one. Used by a project's
// Activity tab, a task's History and the workspace history in Settings.

import { useEffect, useRef, useState } from "react";

import { LoadError } from "@/components/load-error";
import { Button } from "@/components/ui/button";
import {
  activityText,
  groupByRequest,
  mergeFeeds,
  movedDates,
  personName,
  taskName,
  type ActivityGroup,
  type ActivityNames,
  type Feed,
} from "@/lib/activity";
import { errorMessage } from "@/lib/api";
import { cn, fullDateTime, timeAgo } from "@/lib/utils";

/**
 * `load` gets a page (`before` for older ones). `reloadKey` says which feed this is: a new key
 * starts again from the newest page. It also loads again whenever the page is shown.
 */
export function ActivityFeed({
  load,
  reloadKey,
  projectKey,
  emptyText = "Nothing has changed yet.",
  className,
}: {
  load: (before?: number | null) => Promise<Feed>;
  reloadKey: string;
  projectKey: string | null;
  emptyText?: string;
  className?: string;
}) {
  const [feed, setFeed] = useState<{ key: string; data: Feed } | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [more, setMore] = useState<{ busy: boolean; failure: string | null }>({ busy: false, failure: null });
  const [attempt, setAttempt] = useState(0);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });
  // Each first-page load gets a number, so an older page only joins the feed it was asked for.
  const generation = useRef(0);

  useEffect(() => {
    let current = true; // answers for a hidden page or an old key are ignored
    generation.current++;
    loadRef.current().then(
      (data) => {
        if (!current) return;
        setFeed({ key: reloadKey, data });
        setFailure(null);
        setMore({ busy: false, failure: null });
      },
      (err) => {
        if (current) setFailure(errorMessage(err));
      },
    );
    return () => {
      current = false;
    };
  }, [reloadKey, attempt]);

  const shown = feed?.key === reloadKey ? feed.data : null;

  async function loadMore() {
    if (!shown?.next_before) return;
    const mine = generation.current;
    setMore({ busy: true, failure: null });
    try {
      const older = await loadRef.current(shown.next_before);
      if (mine !== generation.current) return;
      setFeed((current) => (current ? { ...current, data: mergeFeeds(current.data, older) } : current));
      setMore({ busy: false, failure: null });
    } catch (err) {
      if (mine === generation.current) setMore({ busy: false, failure: errorMessage(err) });
    }
  }

  if (!shown) {
    return failure ? (
      <LoadError title="Couldn't load the history" body={failure} onRetry={() => setAttempt((n) => n + 1)} />
    ) : (
      <p role="status" className="text-sm text-muted-foreground">
        Loading history…
      </p>
    );
  }
  const names: ActivityNames = { feed: shown, projectKey };
  const all = groupByRequest(shown.items);
  // The oldest change on a page may go on into the next one, and the row saying what it was can
  // be there. Hold it back until Load more brings the rest, unless it's all there is (a change
  // bigger than a page shows as far as it has loaded).
  const groups = shown.next_before && all.length > 1 ? all.slice(0, -1) : all;
  return (
    <div className={cn("flex flex-col gap-3", className)}>
      {failure && (
        <LoadError title="Couldn't refresh the history" body={failure} onRetry={() => setAttempt((n) => n + 1)} />
      )}
      {groups.length === 0 ? (
        <p className="text-sm text-muted-foreground">{emptyText}</p>
      ) : (
        <ol className="flex flex-col divide-y divide-border">
          {groups.map((g) => (
            <Entry key={g.key} group={g} names={names} />
          ))}
        </ol>
      )}
      {more.failure && <p className="text-sm text-critical">Couldn&apos;t load more: {more.failure}</p>}
      {shown.next_before && (
        <Button variant="outline" className="self-start" disabled={more.busy} onClick={loadMore}>
          {more.busy ? "Loading…" : "Load more"}
        </Button>
      )}
    </div>
  );
}

function Entry({ group, names }: { group: ActivityGroup; names: ActivityNames }) {
  const moved = group.moved.length;
  return (
    <li className="flex flex-col gap-1 py-3 text-sm">
      <p className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium">{personName(group.actorId, names)}</span>
        <time dateTime={group.createdAt} title={fullDateTime(group.createdAt)} className="text-xs text-muted-foreground">
          {timeAgo(group.createdAt)}
        </time>
      </p>
      {group.rows.length > 0 ? (
        <ul className="flex flex-col gap-0.5">
          {group.rows.map((row) => (
            <li key={row.id} className="wrap-anywhere">
              {activityText(row, names)}
            </li>
          ))}
        </ul>
      ) : (
        // Its own row isn't in this feed: a holiday or working days, which belong to the workspace.
        <p>Dates moved after a calendar change.</p>
      )}
      {moved > 0 && (
        <details className="text-muted-foreground">
          <summary className="w-fit cursor-pointer rounded-sm focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none">
            Moved {moved} {moved === 1 ? "task" : "tasks"}
          </summary>
          <ul className="mt-1 flex flex-col gap-0.5 pl-4">
            {group.moved.map((row) => (
              <li key={row.id} className="wrap-anywhere">
                {taskName(row.entity_id, names)}: {movedDates(row)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}
