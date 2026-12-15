"use client";

// The Workload grid: a table of people × days with a sticky name column and header, red cells
// with a "!" when over the limit, and the key. Cells with work are buttons that pick the day.
// Drawing only: the hours and what's over come from the server.

import type { DayCell } from "@/components/workload-day";
import { personDetail, type Member } from "@/lib/team";
import { dayNumber, monthSpans } from "@/lib/timeline";
import { cn } from "@/lib/utils";
import { formatHours, type Workload as WorkloadData, type WorkloadRow } from "@/lib/workload";
import { formatDay } from "@/lib/workspace";

const CELL = 44; // pixels per day

// ---- the grid ----

export function Grid({
  data,
  members,
  isAdmin,
  today,
  picked,
  onPick,
}: {
  data: WorkloadData;
  members: ReadonlyMap<string, Member>;
  isAdmin: boolean;
  today: string;
  picked: DayCell | null;
  onPick: (cell: DayCell) => void;
}) {
  const first = dayNumber(data.start);
  const months = monthSpans({ first, last: dayNumber(data.end) });
  const rows = [...data.people, ...(data.unassigned.cells.length > 0 ? [data.unassigned] : [])];

  return (
    // `relative` keeps the screen-reader text inside the box, or the page itself would scroll sideways.
    <div className="relative max-h-[calc(100dvh-15rem)] min-h-40 overflow-auto overscroll-x-contain rounded-2xl bg-card shadow-card [--name:9.5rem] sm:[--name:14rem]">
      <table className="border-separate border-spacing-0 text-sm" aria-label={`Workload in ${data.start} to ${data.end}`}>
        <thead className="sticky top-0 z-20 bg-card">
          <tr aria-hidden="true">
            <th className="sticky left-0 z-30 w-(--name) min-w-(--name) bg-card" />
            {months.map((m) => (
              <th
                key={m.start}
                colSpan={m.days}
                className="h-6 truncate border-l border-grid px-1.5 text-left text-xs font-medium"
              >
                {m.label}
              </th>
            ))}
            <th className="bg-card" />
          </tr>
          <tr>
            <th
              scope="col"
              className="sticky left-0 z-30 border-r border-b border-border bg-card px-3 pb-1.5 text-left text-xs font-medium text-muted-foreground"
            >
              Person
            </th>
            {data.days.map((d) => (
              <th
                key={d.day}
                scope="col"
                title={d.holiday ? `${formatDay(d.day)}: ${d.holiday}` : formatDay(d.day)}
                className={cn(
                  "h-8 border-b border-border text-center text-[11px] font-normal tabular-nums",
                  d.working ? "text-foreground" : "bg-foreground/5 text-muted-foreground",
                  d.day === today && "font-semibold text-link",
                )}
                style={{ width: CELL, minWidth: CELL }}
              >
                <span aria-hidden="true">{Number(d.day.slice(8))}</span>
                <span className="sr-only">
                  {formatDay(d.day)}
                  {d.holiday ? `, ${d.holiday}` : d.working ? "" : ", not a working day"}
                </span>
              </th>
            ))}
            <th scope="col" className="border-b border-l border-border bg-card px-3 text-right text-xs font-medium text-muted-foreground">
              Total
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <Row
              key={row.user_id ?? "unassigned"}
              row={row}
              data={data}
              detail={row.user_id ? personDetail(members, row.user_id, isAdmin) : null}
              today={today}
              pickedDay={picked && picked.userId === row.user_id ? picked.day : null}
              onPick={(day) => onPick({ userId: row.user_id, day })}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Row({
  row,
  data,
  detail,
  today,
  pickedDay,
  onPick,
}: {
  row: WorkloadRow;
  data: WorkloadData;
  detail: string | null;
  today: string;
  pickedDay: string | null;
  onPick: (day: string) => void;
}) {
  const cells = new Map(row.cells.map((c) => [c.day, c]));
  const unassigned = row.user_id === null;
  const name = unassigned ? "Unassigned" : (row.full_name ?? "");

  return (
    <tr className="h-10">
      <th
        scope="row"
        className="sticky left-0 z-10 w-(--name) max-w-(--name) border-r border-b border-border bg-card px-3 text-left font-normal"
      >
        <span className={cn("block truncate", unassigned ? "text-muted-foreground italic" : "font-medium")}>{name}</span>
        {detail && <span className="block truncate text-xs text-muted-foreground">{detail}</span>}
      </th>
      {data.days.map((d) => {
        const cell = cells.get(d.day);
        const over = cell?.over ?? false;
        const hours = cell ? formatHours(cell.hours) : "";
        const label = cell
          ? over
            ? `${hours} hours, over the limit by ${formatHours(cell.hours - data.limit)}`
            : `${hours} hours`
          : "";
        return (
          <td
            key={d.day}
            title={cell ? `${name}, ${formatDay(d.day)}: ${label}` : undefined}
            className={cn(
              "border-b border-l border-grid text-center tabular-nums",
              !d.working && "bg-foreground/5",
              d.day === today && "shadow-[inset_0_0_0_1px_var(--brand)]",
              over && "bg-critical-soft font-semibold text-critical",
            )}
          >
            {cell && (
              // Each cell with work opens the list of its tasks under the grid.
              <button
                type="button"
                aria-expanded={pickedDay === d.day}
                aria-controls={pickedDay === d.day ? "workload-day" : undefined}
                onClick={() => onPick(d.day)}
                className={cn(
                  "size-full min-h-10 cursor-pointer hover:bg-foreground/5 focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none focus-visible:ring-inset",
                  pickedDay === d.day && "ring-2 ring-link ring-inset",
                )}
              >
                <span aria-hidden="true">
                  {over && "!"}
                  {hours}
                </span>
                <span className="sr-only">
                  {name}, {formatDay(d.day)}: {label}. Show its tasks
                </span>
              </button>
            )}
          </td>
        );
      })}
      <td className="border-b border-l border-border px-3 text-right font-medium tabular-nums">
        {formatHours(row.total)}
        <span className="sr-only"> hours in these weeks</span>
      </td>
    </tr>
  );
}

// ---- key ----

export function Key({ limit }: { limit: number }) {
  return (
    <div className="flex flex-col gap-1.5 text-xs text-muted-foreground">
      <p className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        <span>Planned hours per day.</span>
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-flex h-5 items-center rounded-sm bg-critical-soft px-1.5 font-semibold text-critical">
            !10
          </span>
          More than {formatHours(limit)} hours
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-block size-4 rounded-sm bg-foreground/5" />
          Weekend or holiday
        </span>
      </p>
      <p>
        Each person&apos;s hours include their open tasks in other active projects you can see. Done tasks,
        milestones and tasks with subtasks aren&apos;t counted.
      </p>
    </div>
  );
}
