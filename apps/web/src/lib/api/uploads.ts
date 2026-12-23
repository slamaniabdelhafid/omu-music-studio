"use client";

import { useCallback } from "react";
import { ApiError, unwrap, useApi, type Schemas } from "./client";

export type UploadKind = "reference_upload" | "sample_upload" | "voice_clip" | "hum_upload" | "voice_take";

export type UploadProgress = { loaded: number; total: number };

const MAX_MB: Record<UploadKind, number> = { reference_upload: 50, sample_upload: 25, voice_clip: 25, hum_upload: 15, voice_take: 50 };
const ACCEPT = ".wav,.mp3,.flac,.ogg,.m4a,.aac,.webm,audio/*";

export const uploadRules = { MAX_MB, ACCEPT };

/** Browsers sometimes leave file.type empty; infer from the extension so the API can check it. */
function contentTypeOf(file: File): string {
  if (file.type) return file.type;
  const ext = file.name.toLowerCase().split(".").pop();
  const byExt: Record<string, string> = {
    wav: "audio/wav", mp3: "audio/mpeg", flac: "audio/flac", ogg: "audio/ogg",
    m4a: "audio/mp4", aac: "audio/aac", webm: "audio/webm",
  };
  return byExt[ext ?? ""] ?? "application/octet-stream";
}

/** Run one request with a deadline; a timeout or dropped connection becomes a readable ApiError. */
async function stepWithin<T>(ms: number, message: string, run: (deadline: AbortSignal) => Promise<T>): Promise<T> {
  try {
    return await run(AbortSignal.timeout(ms));
  } catch (err) {
    if (err instanceof ApiError) throw err;
    throw new ApiError(0, { detail: `${message} Check your connection and try again.` });
  }
}

/** PUT straight to storage with progress (fetch can't report upload progress). */
function putWithProgress(
  target: Schemas["UploadTargetOut"],
  file: File,
  onProgress: (p: UploadProgress) => void,
  signal?: AbortSignal,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(target.method, target.url);
    // Generous for a 50 MB file on a slow line, but never forever.
    xhr.timeout = 10 * 60_000;
    xhr.ontimeout = () => reject(new ApiError(0, { detail: "The upload timed out." }));
    for (const [k, v] of Object.entries(target.headers)) xhr.setRequestHeader(k, v);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress({ loaded: e.loaded, total: e.total });
    xhr.onload = () => (xhr.status < 300 ? resolve() : reject(new ApiError(xhr.status, { detail: "Upload failed." })));
    xhr.onerror = () => reject(new ApiError(0, { detail: "Upload failed. Check your connection." }));
    signal?.addEventListener("abort", () => xhr.abort());
    xhr.send(file);
  });
}

/**
 * Upload one audio file: ask the API for a signed target, send the file straight to storage,
 * then ask the API to verify it (size, real audio). Resolves with the ready asset.
 */
export function useUploadAudio() {
  const api = useApi();
  return useCallback(
    async (
      file: File,
      kind: UploadKind,
      onProgress: (p: UploadProgress) => void = () => {},
      signal?: AbortSignal,
    ): Promise<Schemas["AssetOut"]> => {
      if (file.size > MAX_MB[kind] * 1024 * 1024) {
        throw new ApiError(422, { detail: `That file is over ${MAX_MB[kind]} MB.` });
      }
      // Every step has a deadline, so a stalled upload fails with a message instead of sitting at 0%.
      const started = unwrap(
        await stepWithin(20_000, "Couldn’t start the upload.", (deadline) =>
          api.POST("/v1/uploads", {
            body: { kind, filename: file.name, content_type: contentTypeOf(file), size_bytes: file.size },
            signal: deadline,
          }),
        ),
      );
      await putWithProgress(started.upload, file, onProgress, signal);
      return unwrap(
        await stepWithin(60_000, "The upload didn’t finish checking.", (deadline) =>
          api.POST("/v1/uploads/{asset_id}/complete", {
            params: { path: { asset_id: started.asset.id } },
            signal: deadline,
          }),
        ),
      );
    },
    [api],
  );
}
