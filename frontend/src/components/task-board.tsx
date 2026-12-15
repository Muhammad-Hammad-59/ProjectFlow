"use client";

// The project's Board: a column per status, with cards that editors drag to reorder them or
// change their status. Dragging works with a mouse, touch and the keyboard, from a handle.

import {
  DndContext,
  DragOverlay,
  KeyboardSensor,
  PointerSensor,
  closestCorners,
  useDroppable,
  useSensor,
  useSensors,
  type Announcements,
  type DragEndEvent,
  type DragOverEvent,
  type DragStartEvent,
  type KeyboardCoordinateGetter,
  type UniqueIdentifier,
} from "@dnd-kit/core";
import {
  SortableContext,
  arrayMove,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { GripVertical, Plus } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";

import { LoadError } from "@/components/load-error";
import { TaskCard } from "@/components/task-card";
import { closeSubtasksRequest, useTaskView } from "@/components/task-view";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import {
  STATUSES,
  STATUS_LABEL,
  estimateLabel,
  isOverdue,
  openSubtasks,
  tasksApi,
  type Task,
  type TaskStatus,
} from "@/lib/tasks";
import { cn } from "@/lib/utils";

/** The card ids in each column, top to bottom. */
type Columns = Record<TaskStatus, string[]>;

/** Card order as the server keeps it. Positions compare as plain text, never with localeCompare. */
function columnsOf(tasks: readonly Task[]): Columns {
  const columns = Object.fromEntries(STATUSES.map((s) => [s, [] as Task[]])) as Record<TaskStatus, Task[]>;
  for (const t of tasks) columns[t.status].push(t);
  const byPosition = (a: Task, b: Task) =>
    a.position < b.position ? -1 : a.position > b.position ? 1 : a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  return Object.fromEntries(STATUSES.map((s) => [s, columns[s].sort(byPosition).map((t) => t.id)])) as Columns;
}

function isStatus(id: UniqueIdentifier): id is TaskStatus {
  return (STATUSES as readonly UniqueIdentifier[]).includes(id);
}

/** The column a card or column id belongs to. */
function columnOf(columns: Columns, id: UniqueIdentifier): TaskStatus | null {
  if (isStatus(id)) return id;
  return STATUSES.find((s) => columns[s].includes(String(id))) ?? null;
}

/**
 * Where a card dropped on `overId` lands: its column, the column's new order, and its index.
 * Within a column it takes the place of the card it's over. Null outside the columns.
 */
function landing(columns: Columns, activeId: UniqueIdentifier, overId: UniqueIdentifier) {
  const status = columnOf(columns, activeId);
  if (!status || !columnOf(columns, overId)) return null;
  const items = columns[status];
  const overIndex = items.indexOf(String(overId));
  const order =
    overIndex >= 0 && overId !== activeId ? arrayMove(items, items.indexOf(String(activeId)), overIndex) : items;
  return { status, order, index: order.indexOf(String(activeId)) };
}

/**
 * Arrow keys for a dragged card. Up and Down stay in the card's column: otherwise, from the last
 * card, Down would jump to a card lower down in the next column.
 */
const keyboardCoordinates: KeyboardCoordinateGetter = (event, args) => {
  const { active, droppableContainers } = args.context;
  if ((event.code !== "ArrowUp" && event.code !== "ArrowDown") || !active) {
    return sortableKeyboardCoordinates(event, args);
  }
  const column = active.data.current?.sortable?.containerId;
  const inColumn = droppableContainers
    .getEnabled()
    .filter((d) => d.id === column || d.data.current?.sortable?.containerId === column);
  const limited = Object.assign(new Map(inColumn.map((d) => [d.id, d])), {
    getEnabled: () => inColumn,
    toArray: () => inColumn,
    getNodeFor: (id: UniqueIdentifier) => droppableContainers.getNodeFor(id),
  }) as unknown as typeof droppableContainers;
  return sortableKeyboardCoordinates(event, { ...args, context: { ...args.context, droppableContainers: limited } });
};

export function TaskBoard() {
  const ws = useWorkspace();
  const { project } = useProject();
  const view = useTaskView();
  const { tasks, failure, reload, editable } = view;

  // While a card is dragged or saved, the board shows this order, so a reload can't move cards
  // under the user. Card contents still come from the latest tasks.
  const [frozen, setFrozen] = useState<Columns | null>(null);
  const frozenRef = useRef<Columns | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [hides, setHides] = useState(0);
  // Where the dragged card started: its column and the card above it.
  const origin = useRef<{ status: TaskStatus; afterId: string | null } | null>(null);

  function freeze(columns: Columns | null) {
    frozenRef.current = columns;
    setFrozen(columns);
  }

  // Leaving the page cancels a drag. A save already sent may still finish.
  useLayoutEffect(
    () => () => {
      freeze(null);
      setActiveId(null);
      setHides((n) => n + 1);
    },
    [],
  );

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: keyboardCoordinates }),
  );

  const byId = new Map((tasks ?? []).map((t) => [t.id, t]));
  const columns = frozen ?? columnsOf(tasks ?? []);

  // ---- saving ----

  async function save(task: Task, status: TaskStatus, afterId: string | null, closeSubtasks: boolean) {
    setSaving(true);
    try {
      const moved = await tasksApi.move(ws.id, project.id, task.id, {
        version: task.version,
        status,
        after_id: afterId,
        ...(closeSubtasks && { close_subtasks: true }),
      });
      view.saved(moved, `${task.key} moved to ${STATUS_LABEL[status]}.`);
    } catch (err) {
      view.refused(err);
      reload(); // the card goes back to where the server has it
      throw err;
    } finally {
      setSaving(false);
      freeze(null);
    }
  }

  // ---- dragging ----

  function handleDragStart({ active }: DragStartEvent) {
    const start = columnsOf(tasks ?? []);
    const status = columnOf(start, active.id);
    if (!status) return;
    const index = start[status].indexOf(String(active.id));
    origin.current = { status, afterId: start[status][index - 1] ?? null };
    view.startChange();
    freeze(start);
    setActiveId(String(active.id));
  }

  /** Moving over another column puts the card there straight away, so it can be placed among its cards. */
  function handleDragOver({ active, over }: DragOverEvent) {
    const current = frozenRef.current;
    if (!over || !current) return;
    const from = columnOf(current, active.id);
    const to = columnOf(current, over.id);
    if (!from || !to || from === to) return;
    const target = current[to].filter((id) => id !== active.id);
    const overIndex = target.indexOf(String(over.id));
    target.splice(overIndex >= 0 ? overIndex : target.length, 0, String(active.id));
    freeze({ ...current, [from]: current[from].filter((id) => id !== active.id), [to]: target });
  }

  function handleDragEnd({ active, over }: DragEndEvent) {
    setActiveId(null);
    const current = frozenRef.current;
    const task = byId.get(String(active.id));
    const land = current && over ? landing(current, active.id, over.id) : null;
    // Dropped outside a column, or the task is gone: nothing changes.
    if (!current || !land || !task || !tasks) {
      freeze(null);
      return;
    }
    const { status, order, index } = land;
    freeze({ ...current, [status]: order });
    const afterId = order[index - 1] ?? null;
    if (status === origin.current?.status && afterId === origin.current.afterId) {
      freeze(null); // the same place
      return;
    }
    const open = status === "done" && task.status !== "done" ? openSubtasks(task, tasks) : [];
    if (open.length > 0) {
      // The card waits in Done while the question is open. Cancel puts it back.
      view.ask(
        closeSubtasksRequest(task, open.length, () => save(task, status, afterId, true)),
        () => freeze(null),
      );
      return;
    }
    save(task, status, afterId, false).catch((err) =>
      view.setError({ title: `Couldn't move ${task.key}`, body: errorMessage(err) }),
    );
  }

  // ---- what to show ----

  const title = (id: UniqueIdentifier) => {
    const t = byId.get(String(id));
    return t ? `${t.key} ${t.title}` : "The task";
  };
  const place = (activeId: UniqueIdentifier, overId: UniqueIdentifier) => {
    const land = landing(frozenRef.current ?? columns, activeId, overId);
    if (!land) return "no column";
    return `${STATUS_LABEL[land.status]}, position ${land.index + 1} of ${land.order.length}`;
  };
  // Read out by screen readers, with task and column names.
  const announcements: Announcements = {
    onDragStart: ({ active }) => `Picked up ${title(active.id)}.`,
    onDragOver: ({ active, over }) =>
      over ? `${title(active.id)} is in ${place(active.id, over.id)}.` : `${title(active.id)} is not over a column.`,
    onDragEnd: ({ active, over }) =>
      over
        ? `${title(active.id)} was dropped in ${place(active.id, over.id)}.`
        : `${title(active.id)} was dropped outside the columns, so it stays where it was.`,
    onDragCancel: ({ active }) => `Moving ${title(active.id)} was cancelled. It stays where it was.`,
  };

  if (tasks === null) {
    return failure ? (
      <LoadError title="Couldn't load tasks" body={failure} onRetry={reload} />
    ) : (
      <p role="status" className="text-muted-foreground">
        Loading tasks…
      </p>
    );
  }

  const active = activeId ? byId.get(activeId) : undefined;
  const cardProps = (task: Task) => {
    const estimate = estimateLabel(task, tasks);
    return {
      task,
      parentTitle: task.parent_id ? byId.get(task.parent_id)?.title : undefined,
      estimate: estimate === "—" ? undefined : estimate,
      overdue: isOverdue(task, project.today),
    };
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        {tasks.length === 0 && <p className="text-muted-foreground">No tasks yet.</p>}
        {editable && (
          <Button onClick={() => view.openNew()} className="ml-auto">
            <Plus data-icon="inline-start" />
            New task
          </Button>
        )}
      </div>

      {view.messages}

      <DndContext
        key={hides}
        sensors={sensors}
        collisionDetection={closestCorners}
        accessibility={{
          announcements,
          screenReaderInstructions: {
            draggable:
              "To move a task, press Space or Enter on its handle. Use the arrow keys to move it, then Space or Enter to drop it, or Escape to cancel.",
          },
        }}
        onDragStart={handleDragStart}
        onDragOver={handleDragOver}
        onDragEnd={handleDragEnd}
        onDragCancel={() => {
          setActiveId(null);
          freeze(null);
        }}
      >
        {/* On small screens the columns scroll sideways. */}
        <div className="relative grid auto-cols-[minmax(15rem,1fr)] grid-flow-col gap-4 overflow-x-auto pb-2">
          {STATUSES.map((status) => {
            const cards = columns[status].map((id) => byId.get(id)).filter((t): t is Task => t !== undefined);
            return (
              <Column
                key={status}
                status={status}
                ids={cards.map((t) => t.id)}
                onAdd={editable ? () => view.openNew(status) : undefined}
              >
                {cards.map((task) => (
                  <SortableCard
                    key={task.id}
                    {...cardProps(task)}
                    draggable={editable && !saving}
                    canMove={editable}
                    onOpen={() => view.openPanel(task.id)}
                  />
                ))}
              </Column>
            );
          })}
        </div>
        <DragOverlay>
          {active && <TaskCard {...cardProps(active)} handle={<Grip />} className="shadow-pop" />}
        </DragOverlay>
      </DndContext>

      {view.dialogs}
    </div>
  );
}

// ---- pieces ----

function Column({
  status,
  ids,
  onAdd,
  children,
}: {
  status: TaskStatus;
  ids: string[];
  onAdd?: () => void;
  children: React.ReactNode;
}) {
  const { setNodeRef, isOver } = useDroppable({ id: status });
  return (
    <section
      aria-labelledby={`col-${status}`}
      className={cn("flex min-h-64 flex-col gap-3 rounded-2xl bg-subtle p-3", isOver && "ring-2 ring-brand/40")}
    >
      <header className="flex items-center gap-2 px-1">
        <h2 id={`col-${status}`} className="text-sm font-semibold">
          {STATUS_LABEL[status]}
        </h2>
        <span className="rounded-full bg-card px-2 text-xs text-muted-foreground tabular-nums">
          {ids.length}
          <span className="sr-only"> tasks</span>
        </span>
        {onAdd && (
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={onAdd}
            aria-label={`Add a task to ${STATUS_LABEL[status]}`}
            title="Add task"
            className="ml-auto"
          >
            <Plus />
          </Button>
        )}
      </header>
      <SortableContext id={status} items={ids} strategy={verticalListSortingStrategy}>
        {/* The whole column accepts drops, including when it's empty. */}
        <ul ref={setNodeRef} className="flex flex-1 flex-col gap-2.5">
          {children}
          {ids.length === 0 && (
            <li className="rounded-xl border border-dashed border-border px-3 py-6 text-center text-xs text-muted-foreground">
              No tasks
            </li>
          )}
        </ul>
      </SortableContext>
    </section>
  );
}

function Grip() {
  return (
    <span className="-ml-1 flex size-6 items-center justify-center rounded-md text-muted-foreground">
      <GripVertical aria-hidden="true" className="size-4" />
    </span>
  );
}

function SortableCard({
  task,
  draggable,
  canMove,
  ...props
}: React.ComponentProps<typeof TaskCard> & { draggable: boolean; canMove: boolean }) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } =
    useSortable({ id: task.id, disabled: !draggable });
  return (
    <li
      ref={setNodeRef}
      style={{ transform: CSS.Translate.toString(transform), transition }}
      className={cn(isDragging && "opacity-40")}
    >
      <TaskCard
        task={task}
        {...props}
        handle={
          canMove ? (
            <button
              ref={setActivatorNodeRef}
              type="button"
              {...attributes}
              {...listeners}
              aria-label={`Move ${task.key} ${task.title}`}
              disabled={!draggable}
              // touch-none lets a finger drag the handle instead of scrolling the page.
              className="-ml-1 flex size-6 cursor-grab touch-none items-center justify-center rounded-md text-muted-foreground hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none active:cursor-grabbing disabled:cursor-default disabled:opacity-50"
            >
              <GripVertical aria-hidden="true" className="size-4" />
            </button>
          ) : undefined
        }
      />
    </li>
  );
}
