import { create } from "zustand";
import { persist } from "zustand/middleware";

export type BackgroundTaskKind = "preparation" | "lifecycle";

export type BackgroundTaskStatus =
  | "queued"
  | "waiting_ocr"
  | "compiling"
  | "ready"
  | "failed"
  | "uncertain"
  | "cancelled";

export type BackgroundTask = {
  id: string; // intentId or actionId
  kind: BackgroundTaskKind;
  workspaceId: string;
  collectionId: string;
  sourceId: string;
  sourceTitle: string;
  fileName: string;
  status: BackgroundTaskStatus;
  step: string;
  errorCode: string | null;
  createdAt: string;
  startedAt?: string | null;
  finishedAt?: string | null;
  durationMs?: number | null;
  isDismissed?: boolean;
};

type BackgroundTasksState = {
  tasks: BackgroundTask[];
  isExpanded: boolean;
  registerPreparationTask: (task: {
    id: string;
    workspaceId: string;
    collectionId: string;
    sourceId: string;
    sourceTitle: string;
    fileName: string;
  }) => void;
  updateTaskStatus: (
    id: string,
    update: {
      status?: BackgroundTaskStatus;
      step?: string;
      errorCode?: string | null;
      startedAt?: string | null;
      finishedAt?: string | null;
      durationMs?: number | null;
    },
  ) => void;
  dismissTask: (id: string) => void;
  clearCompleted: () => void;
  toggleExpanded: () => void;
  setExpanded: (expanded: boolean) => void;
};

const ACTIVE_TASK_STATUSES = new Set<BackgroundTaskStatus>([
  "queued",
  "waiting_ocr",
  "compiling",
]);
const MAX_FINISHED_HISTORY = 20;

function pruneTasks(tasks: BackgroundTask[]): BackgroundTask[] {
  let finishedKept = 0;
  return tasks.filter((task) => {
    if (ACTIVE_TASK_STATUSES.has(task.status)) {
      return true;
    }
    if (finishedKept < MAX_FINISHED_HISTORY) {
      finishedKept += 1;
      return true;
    }
    return false;
  });
}

export const useBackgroundTasksStore = create<BackgroundTasksState>()(
  persist(
    (set) => ({
      tasks: [],
      isExpanded: true,

      registerPreparationTask: (item) =>
        set((state) => {
          // Avoid duplicate entry
          const existing = state.tasks.find((t) => t.id === item.id);
          if (existing) {
            return {
              tasks: state.tasks.map((t) =>
                t.id === item.id ? { ...t, isDismissed: false } : t,
              ),
              isExpanded: true,
            };
          }
          const newTask: BackgroundTask = {
            id: item.id,
            kind: "preparation",
            workspaceId: item.workspaceId,
            collectionId: item.collectionId,
            sourceId: item.sourceId,
            sourceTitle: item.sourceTitle,
            fileName: item.fileName,
            status: "queued",
            step: "Đã nhận yêu cầu",
            errorCode: null,
            createdAt: new Date().toISOString(),
            isDismissed: false,
          };
          return {
            tasks: pruneTasks([newTask, ...state.tasks]),
            isExpanded: true,
          };
        }),

      updateTaskStatus: (id, update) =>
        set((state) => {
          const existing = state.tasks.find((t) => t.id === id);
          if (!existing) return state;
          const nextStatus = update.status ?? existing.status;
          const nextStep = update.step ?? existing.step;
          const nextErrorCode =
            update.errorCode !== undefined
              ? update.errorCode
              : existing.errorCode;
          const nextStartedAt =
            update.startedAt !== undefined
              ? update.startedAt
              : existing.startedAt;
          const nextFinishedAt =
            update.finishedAt !== undefined
              ? update.finishedAt
              : existing.finishedAt;
          const nextDurationMs =
            update.durationMs !== undefined
              ? update.durationMs
              : existing.durationMs;
          if (
            existing.status === nextStatus &&
            existing.step === nextStep &&
            existing.errorCode === nextErrorCode &&
            existing.startedAt === nextStartedAt &&
            existing.finishedAt === nextFinishedAt &&
            existing.durationMs === nextDurationMs
          ) {
            return state;
          }
          return {
            tasks: state.tasks.map((t) =>
              t.id === id
                ? {
                    ...t,
                    status: nextStatus,
                    step: nextStep,
                    errorCode: nextErrorCode,
                    startedAt: nextStartedAt,
                    finishedAt: nextFinishedAt,
                    durationMs: nextDurationMs,
                  }
                : t,
            ),
          };
        }),

      dismissTask: (id) =>
        set((state) => ({
          tasks: state.tasks.map((t) =>
            t.id === id ? { ...t, isDismissed: true } : t,
          ),
        })),

      clearCompleted: () =>
        set((state) => ({
          tasks: state.tasks.filter(
            (t) =>
              t.status !== "ready" &&
              t.status !== "failed" &&
              t.status !== "cancelled",
          ),
        })),

      toggleExpanded: () => set((state) => ({ isExpanded: !state.isExpanded })),
      setExpanded: (expanded) => set({ isExpanded: expanded }),
    }),
    {
      name: "qnu_background_tasks_v2",
      partialize: (state) => ({
        // Keep all active tasks across reloads and bound finished history
        tasks: pruneTasks(state.tasks),
      }),
    },
  ),
);
