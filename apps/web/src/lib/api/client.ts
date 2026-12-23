"use client";

import { useAuth } from "@clerk/nextjs";
import createClient, { type Middleware } from "openapi-fetch";
import { useMemo } from "react";
import { LOCAL_AUTH } from "@/lib/modes";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** Error carrying the API's status and parsed body, so screens can react to 402/409/422. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: unknown,
  ) {
    super(describe(status, body));
  }
}

function describe(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (status === 402) return "Not enough credits for this.";
  return `Request failed (${status}).`;
}

type GetToken = () => Promise<string | null>;
const noToken: GetToken = async () => null;

function useClerkToken(): GetToken {
  return useAuth().getToken;
}
function useNoToken(): GetToken {
  return noToken;
}
// Chosen once at build: local auth (D-041) has no Clerk provider, so its hook must never run.
const useSessionToken = LOCAL_AUTH ? useNoToken : useClerkToken;

/** The typed API client: with the signed-in user's Clerk session token, or none in local auth. */
export function useApi() {
  const getToken = useSessionToken();
  return useMemo(() => {
    const client = createClient<paths>({ baseUrl: API_URL });
    const auth: Middleware = {
      async onRequest({ request }) {
        // Right after sign-in Clerk can take a moment to have a session token; waiting briefly
        // here avoids a burst of 401s (and a flash of "couldn't load") on the first screen.
        let token = await getToken();
        for (let i = 0; !token && !LOCAL_AUTH && i < 20; i++) {
          await new Promise((r) => setTimeout(r, 250));
          token = await getToken();
        }
        if (token) request.headers.set("Authorization", `Bearer ${token}`);
        return request;
      },
    };
    client.use(auth);
    return client;
  }, [getToken]);
}

/** Unwrap an openapi-fetch result: return data or throw ApiError. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || result.data === undefined) {
    throw new ApiError(result.response.status, result.error ?? null);
  }
  return result.data;
}
