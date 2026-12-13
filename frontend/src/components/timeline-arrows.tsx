// The arrows between linked tasks on the Timeline: from the end of the task waited for to the
// start of the task that waits. Drawn in one SVG under the bars. Screen readers get the same
// links from each row's text ("waits for ..."), so the drawing is hidden from them.

import { useId } from "react";

import { ROW_HEIGHT } from "@/lib/timeline";

/** Where a task's bar is drawn: x of its left and right edges, and its row. */
export interface BarBox {
  left: number;
  right: number;
  row: number;
  critical: boolean;
}

const STUB = 8; // how far an arrow leaves a bar before turning

function path(from: BarBox, to: BarBox): string {
  const y1 = from.row * ROW_HEIGHT + ROW_HEIGHT / 2;
  const y2 = to.row * ROW_HEIGHT + ROW_HEIGHT / 2;
  const x1 = from.right;
  const x2 = to.left;
  if (x2 - x1 >= STUB * 2) {
    return `M ${x1} ${y1} H ${x1 + STUB} V ${y2} H ${x2}`;
  }
  // The next task starts right after (or a milestone sits on the same day): go round, between the rows.
  const between = y2 > y1 ? to.row * ROW_HEIGHT : (to.row + 1) * ROW_HEIGHT;
  return `M ${x1} ${y1} H ${x1 + STUB} V ${between} H ${x2 - STUB} V ${y2} H ${x2}`;
}

export function TimelineArrows({
  boxes,
  links,
  width,
  height,
}: {
  boxes: ReadonlyMap<string, BarBox>;
  /** [the task waited for, the task that waits] */
  links: readonly (readonly [string, string])[];
  width: number;
  height: number;
}) {
  // useId() has characters that url(#...) can't use.
  const id = `arrow${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const plain = `${id}-plain`;
  const critical = `${id}-critical`;
  return (
    <svg aria-hidden="true" width={width} height={height} className="pointer-events-none absolute inset-0 overflow-visible">
      <defs>
        {[
          [plain, "fill-muted-foreground"],
          [critical, "fill-critical"],
        ].map(([markerId, fill]) => (
          <marker key={markerId} id={markerId} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M 0 0 L 8 4 L 0 8 z" className={fill} />
          </marker>
        ))}
      </defs>
      {links.map(([before, after]) => {
        const from = boxes.get(before);
        const to = boxes.get(after);
        if (!from || !to) return null; // filtered out, or not scheduled yet
        const red = from.critical && to.critical;
        return (
          <path
            key={`${before}-${after}`}
            d={path(from, to)}
            fill="none"
            strokeWidth={red ? 1.75 : 1.25}
            className={red ? "stroke-critical" : "stroke-muted-foreground"}
            markerEnd={`url(#${red ? critical : plain})`}
          />
        );
      })}
    </svg>
  );
}
