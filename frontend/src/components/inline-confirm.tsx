"use client";

// A question inside a panel, instead of a second dialog on top of it. Used by the task panel and
// its comments.

import { useEffect, useId, useRef } from "react";

import type { ConfirmRequest } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";

export function InlineConfirm({ request, onClose }: { request: ConfirmRequest; onClose: () => void }) {
  const id = useId(); // several can be on the page: the task's and a comment's
  const confirmButton = useRef<HTMLButtonElement>(null);
  // Move focus here, so keyboard and screen reader users know a question was asked.
  useEffect(() => confirmButton.current?.focus(), []);
  return (
    <div role="alertdialog" aria-labelledby={`${id}-title`} aria-describedby={`${id}-body`} className="grid gap-3 rounded-lg bg-subtle p-4">
      <p id={`${id}-title`} className="font-semibold">
        {request.title}
      </p>
      <p id={`${id}-body`} className="text-muted-foreground">
        {request.body}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          ref={confirmButton}
          type="button"
          variant={request.destructive ? "destructive" : "default"}
          onClick={() => {
            onClose();
            request.run();
          }}
        >
          {request.confirmLabel}
        </Button>
        <Button type="button" variant="outline" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
