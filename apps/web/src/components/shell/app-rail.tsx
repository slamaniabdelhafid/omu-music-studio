"use client";

import { Banner } from "@/components/ui/banner";
import { Skeleton } from "@/components/ui/states";
import { UserButton } from "@clerk/nextjs";
import { Books, CreditCard, HardDrives, Plus } from "@phosphor-icons/react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { cn } from "cn";
import type { Schemas } from "@/lib/api/client";
import { useGpu, useMe } from "@/lib/api/hooks";
import { gpuIdleNote, unpricedNote } from "@/lib/gpu";
import { AUTH_MODE, LOCAL_AUTH, PERSONAL_MODE } from "@/lib/modes";

const NAV = [
  { href: "/library", label: "Library", icon: Books },
  { href: "/create", label: "New song", icon: Plus },
  { href: "/storage", label: "Storage", icon: HardDrives },
  // Uploads gets its own screen later; for now files are added inside New song.
  // No Billing in personal mode (D-040).
  ...(PERSONAL_MODE ? [] : [{ href: "/billing", label: "Billing", icon: CreditCard }]),
] as const;

const PLAN_LABEL = { free: "Free", pro: "Pro", studio: "Studio" } as const;

/** The main navigation (D-183): a slim rail from 640 px, a bottom tab bar on phones; the GPU
 * status, and outside personal mode the credits and account menu, at its foot. Hidden in the Studio. */
export function AppRail() {
  const pathname = usePathname();
  const me = useMe();
  const gpu = useGpu();
  return <AppRailView pathname={pathname} me={me.data} meError={me.isError} gpu={gpu.data} />;
}

/** The Studio itself (not its chat-edits page) is a full-screen tool: no menu, a back arrow. */
export const isStudio = (pathname: string) => /^\/songs\/[^/]+\/studio\/?$/.test(pathname);

/** The signed-in frame (D-183): the rail beside the page, or the tab bar under it on phones. */
export function AppFrame({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const studio = isStudio(pathname);
  return (
    <div className="flex h-dvh overflow-hidden">
      {!studio && <AppRail />}
      <main className={cn("min-w-0 flex-1 overflow-y-auto", !studio && "max-sm:pb-16")}>{children}</main>
    </div>
  );
}

type Me = {
  credits: number;
  plan: keyof typeof PLAN_LABEL;
  personal_mode?: boolean;
  auth_mode?: "clerk" | "local";
};

export function AppRailView({
  pathname,
  me,
  meError = false,
  showAccount = true,
  gpu,
}: {
  pathname: string;
  me: Me | undefined;
  meError?: boolean;
  showAccount?: boolean;
  gpu?: Schemas["GpuStatusOut"];
}) {
  const mismatch = me?.personal_mode !== undefined && (me.personal_mode !== PERSONAL_MODE || me.auth_mode !== AUTH_MODE);
  // D-183 (UI redesign): a slim 64 px rail from 640 px up; on phones the same items become a
  // bottom tab bar (fixed, 64 px; pages leave room with `pb-16` below 640 px). Nothing is gone:
  // the GPU details and credits sit behind short labels, the full text in a panel and tooltips.
  return (
    <nav
      aria-label="Main"
      className={cn(
        "z-30 flex shrink-0 bg-surface-1",
        "max-sm:fixed max-sm:inset-x-0 max-sm:bottom-0 max-sm:h-16 max-sm:flex-row max-sm:items-stretch max-sm:border-t max-sm:border-n6",
        "sm:relative sm:h-full sm:w-16 sm:flex-col sm:items-center sm:border-r sm:border-n6",
      )}
    >
      <Link href="/library" className="hidden pt-4 pb-3 sm:block" aria-label="OMU home" title="OMU: One Man Union Production">
        <span className="font-serif text-[1.375rem] leading-none text-n1">OMU</span>
      </Link>

      <ul className="flex flex-1 justify-around sm:flex-none sm:flex-col sm:gap-1">
        {NAV.map(({ href, label, icon: Icon }) => {
          const active = pathname === href || pathname.startsWith(`${href}/`) || (href === "/library" && pathname.startsWith("/songs"));
          return (
            <li key={href} className="flex">
              <Link
                href={href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex w-16 flex-col items-center justify-center gap-1 rounded-lg py-2 text-micro font-semibold transition-[background-color,color] duration-(--duration-fast) sm:w-14",
                  active ? "bg-surface-3 text-n1" : "text-n3 hover:bg-n7 hover:text-n1",
                )}
              >
                <Icon aria-hidden weight={active ? "fill" : "regular"} className="size-5" />
                <span className="whitespace-nowrap">{label}</span>
              </Link>
            </li>
          );
        })}
        {gpu && (
          <li className="flex sm:hidden">
            <GpuButton gpu={gpu} side="top" />
          </li>
        )}
      </ul>

      {mismatch && (
        // The web reads PERSONAL_MODE/AUTH_MODE when it starts; the API may have been restarted
        // with different values. Say so instead of showing a half-right screen.
        <div role="alert" className="max-sm:fixed max-sm:inset-x-2 max-sm:bottom-[4.5rem] sm:absolute sm:top-3 sm:left-[4.5rem] sm:w-72">
          <Banner tone="error" compact className="rounded-lg">
            The web app and the API disagree on PERSONAL_MODE or AUTH_MODE. Restart the web app after changing .env.
          </Banner>
        </div>
      )}

      <div className="hidden sm:mt-auto sm:flex sm:flex-col sm:items-center sm:gap-3 sm:pb-4">
        {gpu && <GpuButton gpu={gpu} side="right" />}
        {/* Personal mode has no balance; local auth has no account (D-040, D-041). */}
        {!PERSONAL_MODE && (
          <Link href="/billing" className="flex flex-col items-center gap-0.5 rounded-lg px-1 py-1.5 hover:bg-n7" title={me ? `${me.credits} credits, ${PLAN_LABEL[me.plan]} plan` : "Credits"}>
            <span className="text-micro text-n3">Credits</span>
            {me ? (
              <span className="num text-ui font-semibold text-n1">{me.credits}</span>
            ) : meError ? (
              <span className="text-micro text-alert">Couldn’t load</span>
            ) : (
              <Skeleton className="h-4 w-8" />
            )}
            {me && <span className="text-micro text-n3">{PLAN_LABEL[me.plan]}</span>}
          </Link>
        )}
        {showAccount && !LOCAL_AUTH && <UserButton appearance={{ elements: { avatarBox: "size-8" } }} />}
      </div>
    </nav>
  );
}

/** The GPU status as a short label (dot + word) that opens the full details (D-183). */
function GpuButton({ gpu, side }: { gpu: Schemas["GpuStatusOut"]; side: "top" | "right" }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  const running = gpu.status === "running";
  const short = running ? "GPU on" : gpu.status === "stopped" ? "GPU off" : "GPU";
  const warn = !!unpricedNote(gpu.unpriced_pods);
  return (
    <div ref={box} className="relative flex">
      <button
        type="button"
        aria-expanded={open}
        aria-label={`GPU: ${gpuLabel(gpu)}. Spent $${gpu.spend_usd.toFixed(2)} of $${gpu.cap_usd.toFixed(2)}. Show details`}
        onClick={() => setOpen((o) => !o)}
        className="flex w-16 flex-col items-center justify-center gap-1 rounded-lg py-2 text-micro font-semibold text-n3 hover:bg-n7 hover:text-n1 sm:w-14"
      >
        <span aria-hidden className={cn("size-2 rounded-full", warn ? "bg-alert" : running ? "bg-inst" : "bg-n4")} />
        <span className="whitespace-nowrap">{short}</span>
        <span className="num text-micro font-normal">${gpu.spend_usd.toFixed(2)}</span>
      </button>
      {open && (
        <div
          className={cn(
            "absolute z-40 w-72 rounded-xl border border-n6 bg-surface-3 shadow-2xl shadow-black/60",
            side === "right" ? "bottom-0 left-[calc(100%+8px)]" : "right-0 bottom-[calc(100%+8px)]",
          )}
        >
          <GpuPill gpu={gpu} />
        </div>
      )}
    </div>
  );
}

function gpuLabel(gpu: Schemas["GpuStatusOut"]): string {
  return gpu.status === "running"
    ? `running ${Math.floor((gpu.running_for_s ?? 0) / 60)} min${gpu.session_cost_usd != null ? ` · $${gpu.session_cost_usd.toFixed(2)}` : ""}`
    : gpu.status === "stopped"
      ? "stopped"
      : gpu.status === "not_configured"
        ? "not set up"
        : "status unknown";
}

/** The rented GPU at a glance (D-059): running or stopped, for how long, what this session
 * costs, and Phase 3 spend against the cap. Status only; starting is `scripts/gpu.py start`. */
function GpuPill({ gpu }: { gpu: Schemas["GpuStatusOut"] }) {
  const running = gpu.status === "running";
  const label = gpuLabel(gpu);
  // The real name once the GPU service's CUDA check has passed (D-075), without the vendor
  // prefix so the pill stays short; the full name is in the tooltip.
  const name = gpu.gpu?.replace(/^NVIDIA (GeForce )?/, "");
  const note = gpuIdleNote(gpu);
  const unpriced = unpricedNote(gpu.unpriced_pods);
  return (
    <div role="status" className="flex flex-col gap-1.5 px-4 py-3">
      <span
        title={gpu.gpu ?? undefined}
        className="inline-flex w-fit items-center gap-2 rounded-full bg-n7 px-3 py-1 text-caption text-n1 ring-1 ring-n6 ring-inset"
      >
        <span aria-hidden className={cn("size-1.5 rounded-full", running ? "bg-inst" : "bg-n4")} />
        {name ? `${name} · ${label}` : `GPU · ${label}`}
      </span>
      <span className="num text-caption text-n2">
        Spent ${gpu.spend_usd.toFixed(2)} of ${gpu.cap_usd.toFixed(2)}
        {gpu.ask_at_usd < gpu.cap_usd && ` (start refused from $${gpu.ask_at_usd.toFixed(2)})`}
      </span>
      {unpriced && <span className="text-caption text-alert">{unpriced}</span>}
      {note && <span className="text-caption text-n2">{note}</span>}
    </div>
  );
}
