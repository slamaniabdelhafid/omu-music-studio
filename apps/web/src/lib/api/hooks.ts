"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { unwrap, useApi, type Schemas } from "./client";

export const keys = {
  me: ["me"] as const,
  songs: ["songs"] as const,
  song: (id: string) => ["song", id] as const,
  version: (songId: string, versionId: string) => ["song", songId, "version", versionId] as const,
  generation: (id: string) => ["generation", id] as const,
  billing: ["billing"] as const,
  uploads: (kind?: string) => ["uploads", kind ?? "all"] as const,
  storage: ["storage"] as const,
  gpu: ["gpu"] as const,
  edits: (songId: string) => ["song", songId, "edits"] as const,
  snapshots: (songId: string, versionId: string) => ["song", songId, "snapshots", versionId] as const,
  melodyIdeas: (songId: string) => ["song", songId, "melody-ideas"] as const,
  voiceTakes: (songId: string, versionId: string) => ["song", songId, "voice-takes", versionId] as const,
};

const ACTIVE = new Set(["queued", "running"]);

export function useMe() {
  const api = useApi();
  return useQuery({ queryKey: keys.me, queryFn: async () => unwrap(await api.GET("/v1/me")) });
}

/** The owner's voice profiles for "Sing it in my voice" (D-162). */
export function useVoices() {
  const api = useApi();
  return useQuery({ queryKey: ["voices"], queryFn: async () => unwrap(await api.GET("/v1/voices")) });
}

export function useSongs() {
  const api = useApi();
  return useQuery({
    queryKey: keys.songs,
    queryFn: async () => unwrap(await api.GET("/v1/songs")),
    // Keep the list fresh while anything is in the studio.
    refetchInterval: (q) => (q.state.data?.some((s) => s.status === "generating") ? 4000 : false),
  });
}

export function useSong(id: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: keys.song(id ?? ""),
    enabled: !!id,
    queryFn: async () =>
      unwrap(await api.GET("/v1/songs/{song_id}", { params: { path: { song_id: id! } } })),
    // Poll while the crew works; otherwise refresh before the signed audio URLs expire (15 min).
    refetchInterval: (q) => (q.state.data?.status === "generating" ? 3000 : 10 * 60_000),
  });
}

/** Everything behind one version: takes and scores, the pick, the plan, mix and master. */
export function useVersion(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  return useQuery({
    queryKey: keys.version(songId, versionId ?? ""),
    enabled: !!versionId,
    // A version never changes once made, but its signed audio URLs expire after 15 minutes:
    // refresh well before that so a take still plays after the page has sat open.
    staleTime: 10 * 60_000,
    refetchInterval: 10 * 60_000,
    queryFn: async () =>
      unwrap(
        await api.GET("/v1/songs/{song_id}/versions/{version_id}", {
          params: { path: { song_id: songId, version_id: versionId! } },
        }),
      ),
  });
}

/** Free preview of a revision: who on the crew picks it up, and what it costs. Charges nothing. */
export function useQuoteRevision(songId: string) {
  const api = useApi();
  return useMutation({
    mutationFn: async (instruction: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/regenerate/plan", {
          params: { path: { song_id: songId } },
          body: { instruction },
        }),
      ),
  });
}

/** Revise the song in place (a new version of the same song): an instruction, or a take. */
export function useRevise(songId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: Schemas["RegenerateIn"]) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/regenerate", { params: { path: { song_id: songId } }, body }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.song(songId), exact: true });
      void qc.invalidateQueries({ queryKey: keys.songs });
      void qc.invalidateQueries({ queryKey: keys.me });
    },
  });
}

export function useGeneration(id: string | null | undefined) {
  const api = useApi();
  return useQuery({
    queryKey: keys.generation(id ?? ""),
    enabled: !!id,
    queryFn: async () =>
      unwrap(
        await api.GET("/v1/generations/{generation_id}", {
          params: { path: { generation_id: id! } },
        }),
      ),
    // Poll while the crew is working; stop once the run settles.
    refetchInterval: (q) => (q.state.data && ACTIVE.has(q.state.data.status) ? 2000 : false),
  });
}

/** Resume a song's failed run from where it stopped (charged for the re-run work only). */
export function useRetrySong() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (songId: string) =>
      unwrap(await api.POST("/v1/songs/{song_id}/retry", { params: { path: { song_id: songId } } })),
    onSuccess: (data) => {
      void qc.invalidateQueries({ queryKey: keys.song(data.song_id) });
      void qc.invalidateQueries({ queryKey: keys.songs });
      void qc.invalidateQueries({ queryKey: keys.me });
    },
  });
}

/** Submit a new song (reserves its credits) and refresh the library and balance. */
export function useCreateSong() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: Schemas["CreateSongIn"]) => unwrap(await api.POST("/v1/songs", { body })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.songs });
      void qc.invalidateQueries({ queryKey: keys.me });
    },
  });
}

/** Plan, balance and statement. `poll` (ms) while waiting for Stripe to confirm a checkout. */
export function useBilling(poll: number | false = false) {
  const api = useApi();
  return useQuery({
    queryKey: keys.billing,
    queryFn: async () => unwrap(await api.GET("/v1/billing")),
    refetchInterval: poll,
  });
}

/** Start Stripe Checkout for a plan, or open the Customer Portal; both return a URL to visit. */
export function useBillingRedirect() {
  const api = useApi();
  return useMutation({
    mutationFn: async (target: { kind: "checkout"; plan: "pro" | "studio" } | { kind: "portal" }) =>
      target.kind === "checkout"
        ? unwrap(await api.POST("/v1/billing/checkout", { body: { plan: target.plan } }))
        : unwrap(await api.POST("/v1/billing/portal")),
    onSuccess: ({ url }) => window.location.assign(url),
  });
}

/** Disk use: total, free, and per song (D-053). */
export function useStorage() {
  const api = useApi();
  return useQuery({ queryKey: keys.storage, queryFn: async () => unwrap(await api.GET("/v1/storage")) });
}

/** Step 1 of "clean up unchosen takes": what would be removed. Removes nothing. */
export function useCleanupPreview() {
  const api = useApi();
  return useMutation({
    mutationFn: async (songId: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/cleanup/preview", { params: { path: { song_id: songId } } }),
      ),
  });
}

/** Step 2: remove exactly what the preview listed (the token binds that list). */
export function useCleanupConfirm() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ songId, token }: { songId: string; token: string }) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/cleanup", {
          params: { path: { song_id: songId } },
          body: { token },
        }),
      ),
    onSuccess: (_data, { songId }) => {
      void qc.invalidateQueries({ queryKey: keys.storage });
      void qc.invalidateQueries({ queryKey: keys.song(songId) });
    },
  });
}

/** The rented pod's state and Phase 3 spend, for the rail (D-059). Read-only. */
export function useGpu() {
  const api = useApi();
  return useQuery({
    queryKey: keys.gpu,
    queryFn: async () => unwrap(await api.GET("/v1/gpu")),
    refetchInterval: 60_000,
  });
}

/** The current version's edit list (D-077): batches, effective settings per track, undo/redo. */
export function useEdits(songId: string, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: keys.edits(songId),
    enabled,
    queryFn: async () =>
      unwrap(await api.GET("/v1/songs/{song_id}/edits", { params: { path: { song_id: songId } } })),
  });
}

/**
 * One chat message to the crew: a mix change applied at once, a new-audio change proposed (run
 * only after a confirm, through useRevise), both, or a question back. The response carries the
 * new edit list, which replaces the cached one: the server's list is the one source of truth.
 */
export function useChatEdit(songId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (message: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/chat", { params: { path: { song_id: songId } }, body: { message } }),
      ),
    onSuccess: (data) => {
      qc.setQueryData(keys.edits(songId), data.edits);
      void qc.invalidateQueries({ queryKey: keys.song(songId), exact: true });
    },
  });
}

/** Undo (back) or redo the latest batch of edits. */
export function useEditStep(songId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (back: boolean) =>
      unwrap(
        back
          ? await api.POST("/v1/songs/{song_id}/edits/undo", { params: { path: { song_id: songId } } })
          : await api.POST("/v1/songs/{song_id}/edits/redo", { params: { path: { song_id: songId } } }),
      ),
    onSuccess: (data) => qc.setQueryData(keys.edits(songId), data),
  });
}

/** Named snapshots of the current version's edit list (they stay on their version, like edits). */
export function useSnapshots(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  return useQuery({
    queryKey: keys.snapshots(songId, versionId ?? ""),
    enabled: !!versionId,
    queryFn: async () =>
      unwrap(await api.GET("/v1/songs/{song_id}/snapshots", { params: { path: { song_id: songId } } })),
  });
}

export function useTakeSnapshot(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (name: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/snapshots", { params: { path: { song_id: songId } }, body: { name } }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: keys.snapshots(songId, versionId ?? "") }),
  });
}

/** Restore a snapshot: the server keeps the current list as a snapshot first and returns the new list. */
export function useRestoreSnapshot(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (snapshotId: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/snapshots/{snapshot_id}/restore", {
          params: { path: { song_id: songId, snapshot_id: snapshotId } },
        }),
      ),
    onSuccess: (data) => {
      qc.setQueryData(keys.edits(songId), data);
      void qc.invalidateQueries({ queryKey: keys.snapshots(songId, versionId ?? "") });
    },
  });
}

const pending = (rows: { status: string }[] | undefined) => !!rows?.some((r) => r.status === "pending");

/** A song's hummed melody ideas, polled while the worker is still reading one (D-093). */
export function useMelodyIdeas(songId: string) {
  const api = useApi();
  return useQuery({
    queryKey: keys.melodyIdeas(songId),
    queryFn: async () =>
      unwrap(await api.GET("/v1/songs/{song_id}/melody-ideas", { params: { path: { song_id: songId } } })),
    refetchInterval: (q) => (pending(q.state.data) ? 1500 : 10 * 60_000),
  });
}

export function useAddMelodyIdea(songId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (assetId: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/melody-ideas", {
          params: { path: { song_id: songId } },
          body: { asset_id: assetId },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: keys.melodyIdeas(songId) }),
  });
}

/** Voice takes on one version (D-090, D-094), polled while a check is running. */
export function useVoiceTakes(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  return useQuery({
    queryKey: keys.voiceTakes(songId, versionId ?? ""),
    enabled: !!versionId,
    queryFn: async () =>
      unwrap(
        await api.GET("/v1/songs/{song_id}/voice-takes", {
          params: { path: { song_id: songId }, query: { version_id: versionId! } },
        }),
      ),
    refetchInterval: (q) => (pending(q.state.data) ? 1500 : 10 * 60_000),
  });
}

export function useAddVoiceTake(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (assetId: string) =>
      unwrap(
        await api.POST("/v1/songs/{song_id}/voice-takes", {
          params: { path: { song_id: songId } },
          body: { asset_id: assetId, version_id: versionId ?? null },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: keys.voiceTakes(songId, versionId ?? "") }),
  });
}

/** Delete a melody idea: the server removes the row, then its recording and preview (D-098). */
export function useDeleteMelodyIdea(songId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ideaId: string) => {
      const r = await api.DELETE("/v1/songs/{song_id}/melody-ideas/{idea_id}", {
        params: { path: { song_id: songId, idea_id: ideaId } },
      });
      if (r.error !== undefined) unwrap(r);
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: keys.melodyIdeas(songId) }),
  });
}

/** Delete a voice take; refused (409) while anything else uses its recording (D-098). */
export function useDeleteVoiceTake(songId: string, versionId: string | null | undefined) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (takeId: string) => {
      const r = await api.DELETE("/v1/songs/{song_id}/voice-takes/{take_id}", {
        params: { path: { song_id: songId, take_id: takeId } },
      });
      if (r.error !== undefined) unwrap(r);
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: keys.voiceTakes(songId, versionId ?? "") }),
  });
}
