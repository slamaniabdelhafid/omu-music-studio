"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { unwrap, useApi, type Schemas } from "@/lib/api/client";

export type StudioProject = Schemas["StudioProjectOut"];
export type StudioAsset = Schemas["StudioAssetOut"];
export type StudioJob = Schemas["StudioJobOut"];

export const studioKey = (songId: string) => ["studio", songId] as const;

/** Open the song in the Studio (created on first open; the same project afterwards). */
export function useStudioProject(songId: string) {
  const api = useApi();
  return useQuery({
    queryKey: studioKey(songId),
    queryFn: async () => unwrap(await api.POST("/v1/songs/{song_id}/studio", { params: { path: { song_id: songId } } })),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    retry: 1,
  });
}

export function useSaveStudio(songId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { projectId: string; revision: number; data: unknown }) =>
      unwrap(
        await api.PUT("/v1/studio/{project_id}", {
          params: { path: { project_id: v.projectId } },
          body: { revision: v.revision, data: v.data as Record<string, never> },
        }),
      ),
    onSuccess: (project) => qc.setQueryData(studioKey(songId), project),
  });
}

export function useUploadRecording() {
  const api = useApi();
  return useMutation({
    mutationFn: async (v: { projectId: string; wav: Blob; take: number }) =>
      unwrap(
        await api.PUT("/v1/studio/{project_id}/recordings", {
          params: { path: { project_id: v.projectId }, query: { take: v.take } },
          body: v.wav as unknown as undefined,
          bodySerializer: (b: unknown) => b as BodyInit,
          headers: { "Content-Type": "audio/wav" },
        }),
      ),
  });
}

/** Start a job and poll it until it is done or failed. */
export function useStudioJobs() {
  const api = useApi();
  const start = useCallback(
    async (projectId: string, kind: "process" | "export" | "separate", params: Record<string, unknown>) =>
      unwrap(await api.POST("/v1/studio/{project_id}/jobs", { params: { path: { project_id: projectId } }, body: { kind, params } })),
    [api],
  );
  const get = useCallback(async (jobId: string) => unwrap(await api.GET("/v1/studio/jobs/{job_id}", { params: { path: { job_id: jobId } } })), [api]);
  const run = useCallback(
    async (projectId: string, kind: "process" | "export" | "separate", params: Record<string, unknown>, onUpdate?: (j: StudioJob) => void) => {
      let job = await start(projectId, kind, params);
      onUpdate?.(job);
      // The job runs on the server whatever happens to the connection: a dropped tunnel only
      // pauses the asking. Up to about a minute of failed checks in a row is waited out (D-136).
      let failures = 0;
      for (let i = 0; i < 900 && (job.status === "queued" || job.status === "running"); i++) {
        await new Promise((r) => setTimeout(r, failures ? Math.min(2000 * 2 ** (failures - 1), 15_000) : i < 10 ? 700 : 2000));
        try {
          job = await Promise.race([get(job.id), new Promise<never>((_, no) => setTimeout(() => no(new Error("no answer in 20 s")), 20_000))]);
          failures = 0;
        } catch (err) {
          if (++failures > 6) throw new Error(`lost the connection to your server while it worked (${err instanceof Error ? err.message : "no answer"}); the job may still finish there`);
          continue;
        }
        onUpdate?.(job);
      }
      return job;
    },
    [start, get],
  );
  return { start, get, run };
}
