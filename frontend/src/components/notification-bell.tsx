"use client";

// The bell in the top bar: how many notifications are unread, and the latest 20 in a popup.
// Opening one marks it read and goes to its task, project or the Team page. There are no live
// updates: the count is checked every minute while the tab is visible, and when it gets focus.

import { Popover } from "@base-ui/react/popover";
import { Bell } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { LoadError } from "@/components/load-error";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api";
import {
  CHECK_EVERY_MS,
  badgeCount,
  notificationLink,
  notificationText,
  notificationsApi,
  type NotificationItem,
} from "@/lib/notifications";
import { cn, fullDateTime, timeAgo } from "@/lib/utils";

/** Remount it with `key={workspace id}`, so one workspace's notifications never show in another. */
export function NotificationBell({ workspaceId }: { workspaceId: string }) {
  const [open, setOpen] = useState(false);
  const [unread, setUnread] = useState(0);
  const [items, setItems] = useState<NotificationItem[] | null>(null); // null while loading
  const [failure, setFailure] = useState<string | null>(null);
  const [marking, setMarking] = useState(false);
  // Changes with every local change or newer request, so older answers are ignored.
  const latest = useRef(0);

  // ---- the unread count ----

  useEffect(() => {
    function check() {
      if (document.visibilityState !== "visible") return;
      const request = ++latest.current;
      notificationsApi.unread(workspaceId).then(
        (r) => {
          if (request === latest.current) setUnread(r.unread);
        },
        () => {}, // keep the last count; the next check tries again
      );
    }
    check();
    const timer = window.setInterval(check, CHECK_EVERY_MS);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      latest.current += 1;
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [workspaceId]);

  // ---- the list ----

  const load = useCallback(() => {
    const request = ++latest.current;
    setFailure(null);
    notificationsApi.inbox(workspaceId).then(
      (inbox) => {
        if (request !== latest.current) return;
        setItems(inbox.items);
        setUnread(inbox.unread);
      },
      (err) => {
        if (request === latest.current) setFailure(errorMessage(err));
      },
    );
  }, [workspaceId]);

  function openChange(next: boolean) {
    setOpen(next);
    if (next) {
      setItems(null);
      load();
    }
  }

  /** Mark it read here straight away; the server call can't change where the link goes. */
  function opened(n: NotificationItem) {
    setOpen(false);
    if (n.read_at) return;
    latest.current += 1;
    setUnread((count) => Math.max(0, count - 1));
    setItems((current) => current?.map((i) => (i.id === n.id ? { ...i, read_at: new Date().toISOString() } : i)) ?? null);
    notificationsApi.read(workspaceId, n.id).catch(() => {}); // still unread next time it loads
  }

  async function markAll() {
    setMarking(true);
    try {
      await notificationsApi.readAll(workspaceId);
      latest.current += 1;
      const now = new Date().toISOString();
      setUnread(0);
      setItems((current) => current?.map((i) => ({ ...i, read_at: i.read_at ?? now })) ?? null);
    } catch (err) {
      setFailure(errorMessage(err));
    } finally {
      setMarking(false);
    }
  }

  // ---- drawing ----

  const label = unread > 0 ? `Notifications, ${unread} unread` : "Notifications";
  let body;
  if (failure) {
    body = <LoadError title="Couldn't load notifications" body={failure} onRetry={load} />;
  } else if (items === null) {
    body = (
      <p role="status" className="px-1 py-6 text-center text-muted-foreground">
        Loading…
      </p>
    );
  } else if (items.length === 0) {
    body = <p className="px-1 py-6 text-center text-muted-foreground">You&apos;re all caught up.</p>;
  } else {
    body = (
      <ul className="-mx-2 flex flex-col">
        {items.map((n) => (
          <li key={n.id}>
            <Link
              href={notificationLink(n)}
              onClick={() => opened(n)}
              className="flex gap-3 rounded-lg px-2 py-2.5 outline-none hover:bg-subtle focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              {/* Unread: a dot and bold text, never colour alone. */}
              <span
                aria-hidden="true"
                className={cn("mt-1.5 size-2 shrink-0 rounded-full", n.read_at ? "bg-transparent" : "bg-primary")}
              />
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className={cn("text-sm", !n.read_at && "font-semibold")}>
                  {!n.read_at && <span className="sr-only">Unread: </span>}
                  {notificationText(n)}
                </span>
                <time dateTime={n.created_at} title={fullDateTime(n.created_at)} className="text-xs text-muted-foreground">
                  {timeAgo(n.created_at)}
                </time>
              </span>
            </Link>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <Popover.Root open={open} onOpenChange={openChange}>
      <Popover.Trigger
        render={<Button variant="outline" size="icon" className="relative border-border bg-subtle" aria-label={label} />}
      >
        <Bell />
        {unread > 0 && (
          <span
            aria-hidden="true"
            className="absolute -top-1.5 -right-1.5 grid h-4.5 min-w-4.5 place-items-center rounded-full bg-primary px-1 text-[10px] leading-none font-semibold text-primary-foreground tabular-nums"
          >
            {badgeCount(unread)}
          </span>
        )}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align="end" sideOffset={8} collisionPadding={12} className="z-50">
          <Popover.Popup className="flex max-h-[min(32rem,var(--available-height))] w-[min(24rem,calc(100vw-1.5rem))] flex-col gap-3 overflow-y-auto rounded-2xl bg-popover p-4 text-popover-foreground shadow-pop outline-none">
            <div className="flex items-center justify-between gap-3">
              <Popover.Title className="text-sm font-semibold">Notifications</Popover.Title>
              {items !== null && unread > 0 && (
                <Button variant="ghost" size="xs" onClick={markAll} disabled={marking}>
                  Mark all as read
                </Button>
              )}
            </div>
            {body}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}
