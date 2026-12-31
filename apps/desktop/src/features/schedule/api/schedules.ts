import { http } from "@/shared/api/http";

export const DAYS = [
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
  "sunday",
] as const;

export type Day = (typeof DAYS)[number];

export type When =
  | { repeats: "once"; date: string; time: string }
  | { repeats: "weekly"; days: Day[]; time: string }
  | { repeats: "monthly"; day: number; time: string };

export interface Schedule {
  id: string;
  task: string;
  when: When;
  timezone: string;
  status: "on" | "paused" | "done" | "missed";
  nextRunAt: string | null;
  lastRun: {
    at: string;
    result:
      | "starting"
      | "started"
      | "worked"
      | "failed"
      | "stopped"
      | "sign_in_needed"
      | "unavailable";
  } | null;
  version: number;
}

export type ScheduleChange = Pick<Schedule, "id" | "version"> & {
  task?: string;
  when?: When;
  enabled?: boolean;
};

export const MAX_TASK_LENGTH = 2_000;

export const fetchSchedules = (signal: AbortSignal) =>
  http.get<Schedule[]>("/api/schedules", signal);

export const changeSchedule = ({ id, ...change }: ScheduleChange) =>
  http.patch<Schedule>(`/api/schedules/${id}`, change);

export const deleteSchedule = (id: string) =>
  http.delete<Schedule>(`/api/schedules/${id}`);
