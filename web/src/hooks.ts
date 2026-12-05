import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Task } from "./types";

export function useData<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    if (!path) return;
    try {
      setData(await api.get<T>(path));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, ...deps]);
  useEffect(() => {
    reload();
  }, [reload]);
  return { data, error, reload, setData };
}

/** Polls /api/run while a background job runs; calls onFinish once when it ends. */
export function useTask(initial: Task | null | undefined, onFinish: () => void) {
  const [task, setTask] = useState<Task | null>(initial ?? null);
  const wasRunning = useRef(false);
  useEffect(() => {
    if (initial) setTask(initial);
  }, [initial]);
  const active = !!(task && (task.running || task.busy));
  useEffect(() => {
    if (!active) {
      if (wasRunning.current) {
        wasRunning.current = false;
        onFinish();
      }
      return;
    }
    wasRunning.current = true;
    const t = setInterval(async () => {
      try {
        setTask(await api.get<Task>("/api/run"));
      } catch {
        /* ignore */
      }
    }, 2000);
    return () => clearInterval(t);
  }, [active, onFinish]);
  return { task, setTask, active };
}
