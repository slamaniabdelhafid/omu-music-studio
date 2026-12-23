"use client";

import {
  ChatCircleText,
  CaretDown,
  CaretUp,
  Microphone,
  Plus,
  Scissors,
} from "@phosphor-icons/react";
import Link from "next/link";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { API_URL, ApiError, unwrap, useApi } from "@/lib/api/client";
import {
  useSaveStudio,
  useStudioJobs,
  useStudioProject,
  useUploadRecording,
  type StudioAsset,
  type StudioProject,
} from "@/lib/daw/api";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/dialog";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/states";
import { Engine } from "@/lib/daw/engine";
import {
  AudioQueue,
  loadPeaks,
  type LoadItem,
  type LoadState,
} from "@/lib/daw/loader";
import * as H from "@/lib/daw/history";
import {
  addTrack,
  audibleTrackIds,
  copyClips,
  deleteClips,
  deleteTrack,
  duplicateClip,
  endOf,
  findClip,
  moveTrack,
  newTrack,
  normalize,
  pasteClips,
  setClip,
  setLoop,
  setMaster,
  setTrack,
  splitAt,
  uid,
  type ClipboardItem,
  type Operation,
  type ProjectDoc,
} from "@/lib/daw/model";
import { peaksOf, type Peaks } from "@/lib/daw/peaks";
import { ClipPanel } from "./clip-panel";
import { ContextMenu, type MenuItem } from "./context-menu";
import { ExportDialog } from "./export-dialog";
import { ShortcutsDialog, StudioHint } from "./help";
import { Mixer } from "./mixer";
import { RecordPanel, type RecordingResult } from "./record-panel";
import { HEADER_W, HEADER_W_COMPACT, KIND_COLOR, TRACK_H, clock } from "./theme";
import { Timeline } from "./timeline";
import { Toolbar, type SaveState } from "./toolbar";
import { TrackHeader } from "./track-header";

type Assets = Map<string, StudioAsset>;
type HistAction =
  | { type: "load"; doc: ProjectDoc }
  | { type: "edit"; fn: (base: ProjectDoc) => ProjectDoc; group: string | null }
  | { type: "seal" }
  | { type: "undo" }
  | { type: "redo" };

function reducer(
  state: { h: H.History<ProjectDoc>; base: ProjectDoc | null },
  a: HistAction,
) {
  switch (a.type) {
    case "load":
      return { h: H.start(a.doc), base: null };
    case "edit": {
      // A gesture computes every move from the document as it was when the gesture began.
      const base =
        a.group !== null && a.group === state.h.group && state.base
          ? state.base
          : state.h.present;
      return {
        h: H.push(state.h, a.fn(base), a.group),
        base: a.group !== null ? base : null,
      };
    }
    case "seal":
      return { h: H.seal(state.h), base: null };
    case "undo":
      return { h: H.undo(state.h), base: null };
    case "redo":
      return { h: H.redo(state.h), base: null };
  }
}

export function StudioDaw({ songId }: { songId: string }) {
  const project = useStudioProject(songId);
  if (project.isError) {
    const err = project.error;
    // A sentence first; the server's own words go under it as the detail (D-184).
    const detail = err instanceof ApiError ? err.message : err instanceof Error ? err.message : undefined;
    return (
      <div className="h-full overflow-y-auto bg-surface-1">
        <ErrorState
          title="The Studio couldn’t open this song"
          message="Your song and its recordings are safe on your server; nothing was changed. Try again in a moment, or go back to the song."
          detail={detail}
          onRetry={() => void project.refetch()}
          back={{ href: `/songs/${songId}`, label: "Back to the song" }}
        />
      </div>
    );
  }
  if (!project.data)
    return (
      <div
        className="grid h-full place-items-center bg-surface-1"
        role="status"
      >
        <p className="flex items-center gap-3 text-ui text-n3">
          <Skeleton className="h-1.5 w-24 rounded-full" /> Opening the Studio…
        </p>
      </div>
    );
  return (
    <Workspace key={project.data.id} songId={songId} initial={project.data} />
  );
}

function Workspace({
  songId,
  initial,
}: {
  songId: string;
  initial: StudioProject;
}) {
  const [{ h }, dispatch] = useReducer(reducer, {
    h: H.start(normalize(initial.data)),
    base: null,
  });
  const doc = h.present;
  const [assets, setAssets] = useState<Assets>(
    () => new Map(Object.values(initial.assets).map((a) => [a.id, a])),
  );
  const [peaks, setPeaks] = useState<Map<string, Peaks>>(new Map());
  const [durations, setDurations] = useState<Map<string, number>>(
    () =>
      new Map(
        Object.values(initial.assets).map((a) => [a.id, a.duration_s ?? 0]),
      ),
  );
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [selTrack, setSelTrack] = useState<string | null>(
    doc.tracks[0]?.id ?? null,
  );
  const [playing, setPlaying] = useState(false);
  const [menu, setMenu] = useState<{
    x: number;
    y: number;
    clipId: string;
  } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  type Panel = "none" | "record" | "clip" | "export" | "settings";
  const [panel, setPanelRaw] = useState<Panel>("none");
  const recActive = useRef(false);
  const recStop = useRef<(() => void) | null>(null);
  // While a take is being recorded nothing may close the record panel: it would lose the take
  // (Phase 3 review B-1). Stop first.
  const setPanel = useCallback((next: Panel | ((p: Panel) => Panel)) => {
    setPanelRaw((cur) => {
      const n = typeof next === "function" ? next(cur) : next;
      if (recActive.current && n !== "record") {
        queueMicrotask(() => setNotice("Stop recording first."));
        return cur;
      }
      return n;
    });
  }, []);
  // Closed at first on phones (D-184): the tracks need the height; the Mixer bar opens it.
  const [mixerOpen, setMixerOpen] = useState(() => typeof window === "undefined" || !window.matchMedia("(max-width: 639px)").matches);
  // Drag the bar above the mixer to resize it. On a tall screen it starts tall enough for a whole
  // effect card (its last control and its note), so nothing is hidden at first sight.
  const [mixerH, setMixerH] = useState(() => (typeof window !== "undefined" && window.innerHeight >= 960 ? 340 : 262));
  const mixerDrag = useRef<{ y: number; h: number } | null>(null);
  const [fxTrack, setFxTrack] = useState<string | null>(null);
  const [recState, setRecState] = useState<{
    active: boolean;
    start: number;
    seconds: number;
    trackId: string | null;
  }>({ active: false, start: 0, seconds: 0, trackId: null });
  const [confirmDelete, setConfirmDelete] = useState<{ id: string; name: string; clips: number } | null>(null);
  const [shortcuts, setShortcuts] = useState(false);
  // Is your server reachable? Asked for real (navigator.onLine stays true when an SSH tunnel
  // drops): /healthz every 15 s while the tab is visible, and at once after a failed save.
  const [online, setOnline] = useState(true);
  const probeNow = useRef<() => void>(() => {});
  useEffect(() => {
    let stop = false;
    let timer = 0;
    let misses = 0;
    const probe = async () => {
      window.clearTimeout(timer);
      if (stop) return;
      if (document.visibilityState === "visible") {
        try {
          const r = await fetch(`${API_URL}/healthz`, { cache: "no-store", signal: AbortSignal.timeout(8000) });
          misses = r.ok ? 0 : misses + 1;
        } catch {
          misses += 1; // a slow answer during a big upload is one miss, not "offline"
        }
        if (!stop) setOnline(misses < 2);
        if (misses === 1 && !stop) {
          timer = window.setTimeout(() => void probe(), 3000); // check again soon
          return;
        }
      }
      if (!stop) timer = window.setTimeout(() => void probe(), 15_000);
    };
    probeNow.current = () => void probe();
    timer = window.setTimeout(() => void probe(), 15_000);
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, []);
  const [autoRun, setAutoRun] = useState<{
    op: Operation;
    nonce: number;
  } | null>(null);
  const clipboard = useRef<ClipboardItem[]>([]);

  // --- the engine and the audio --------------------------------------------------------------
  const [engineObj] = useState<Engine | null>(() =>
    typeof window !== "undefined" && typeof AudioContext !== "undefined"
      ? new Engine()
      : null,
  );
  const engine = useRef<Engine | null>(engineObj);
  // Close the AudioContext only on a real unmount: React's StrictMode (development) runs the
  // cleanup once and mounts again, and a closed context can never play or record again.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      setTimeout(() => {
        if (!mounted.current) engineObj?.close();
      }, 0);
    };
  }, [engineObj]);
  useEffect(() => {
    engineObj?.setDoc(doc);
  }, [doc, engineObj]);

  // Loading (D-130): waveforms from the server's peaks at once; audio one file at a time, the
  // tracks you hear first; each decoded file joins playback the moment it is ready.
  const [queue] = useState(
    () =>
      new AudioQueue<AudioBuffer>(
        (data) =>
          engineObj
            ? engineObj.ctx.decodeAudioData(data)
            : Promise.reject(new Error("no audio in this browser")),
        (id, buf) => {
          engineObj?.put(id, buf);
          setPeaks((m) => new Map(m).set(id, peaksOf(buf))); // full detail replaces the server's peaks
          setDurations((m) => new Map(m).set(id, buf.duration));
        },
      ),
  );
  useEffect(() => {
    queue.open();
    return () => queue.close();
  }, [queue]);
  const loads = useSyncExternalStore(
    queue.subscribe,
    queue.getSnapshot,
    queue.getSnapshot,
  );
  const needed = useMemo(() => loadOrder(doc), [doc]);
  const peaksAsked = useRef(new Set<string>());
  useEffect(() => {
    const items: LoadItem[] = [];
    for (const id of needed) {
      const a = assets.get(id);
      if (!a) continue;
      items.push(a);
      if (!peaksAsked.current.has(id)) {
        peaksAsked.current.add(id);
        void loadPeaks(a).then((pk) => {
          if (!pk) return;
          setPeaks((m) => (m.has(id) ? m : new Map(m).set(id, pk)));
          setDurations((m) =>
            m.get(id) ? m : new Map(m).set(id, pk.frames / pk.rate),
          );
        });
      }
    }
    queue.add(items);
  }, [needed, assets, queue]);
  const neededLoads = needed
    .map((id) => loads.get(id))
    .filter((l): l is LoadState => !!l);
  const loadingCount = neededLoads.filter(
    (l) => l.status !== "ready" && l.status !== "error",
  ).length;
  const loadErrors = needed
    .filter((id) => loads.get(id)?.status === "error")
    .map((id) => assets.get(id)?.label ?? "audio");
  const loadProgress = (() => {
    const total = neededLoads.reduce(
      (a, l) =>
        a + (l.status === "ready" ? 1 : l.total ? l.loaded / l.total : 0),
      0,
    );
    return neededLoads.length ? total / neededLoads.length : 1;
  })();

  // --- view ----------------------------------------------------------------------------------
  const lanesBox = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(1000);
  const [pps, setPps] = useState(20);
  const [scrollX, setScrollX] = useState(0);
  const fitted = useRef(false);
  // Phones get narrow track headers (D-184); the lanes take the rest.
  const [compact, setCompact] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 639px)");
    const on = () => setCompact(mq.matches);
    on();
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  const headerW = compact ? HEADER_W_COMPACT : HEADER_W;
  useEffect(() => {
    const el = lanesBox.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const w = el.clientWidth - headerW;
      setWidth(w);
      if (!fitted.current && w > 100) {
        fitted.current = true;
        const end = Math.max(endOf(doc), 10);
        setPps(Math.max(2, (w - 40) / end));
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [doc, headerW]);
  const scrollBy = (
    dx: number,
    zoom?: { factor: number; atSeconds: number },
  ) => {
    if (zoom) {
      const next = Math.min(800, Math.max(2, pps * zoom.factor));
      setScrollX((s) =>
        Math.max(0, zoom.atSeconds - (zoom.atSeconds - s) * (pps / next)),
      );
      setPps(next);
    } else setScrollX((s) => Math.max(0, s + dx));
  };

  // --- the playhead, meters and recording clock, outside React's render ------------------------
  const playingRef = useRef(false);
  const playheadRef = useRef<HTMLDivElement>(null);
  const timeRef = useRef<HTMLSpanElement>(null);
  const [meters] = useState(() => new Map<string, HTMLDivElement>());
  const view = useRef({ pps, scrollX, width });
  useLayoutEffect(() => {
    view.current = { pps, scrollX, width };
  }, [pps, scrollX, width]);
  const posRef = useRef(0);
  // The playhead from the engine itself, not as last drawn: keys can come faster than frames
  // (a split right after moving the playhead by keyboard cut at the old place).
  const position = useCallback(() => engine.current?.position() ?? posRef.current, []);
  useEffect(() => {
    let raf = 0;
    const loop = () => {
      const e = engine.current;
      if (e) {
        const pos = e.tick();
        posRef.current = pos;
        const { pps: p, scrollX: sx, width: w } = view.current;
        const x = (pos - sx) * p;
        if (playheadRef.current)
          playheadRef.current.style.transform = `translateX(${x >= -2 && x <= w + 2 ? x : -9999}px)`;
        if (timeRef.current) timeRef.current.textContent = clock(pos);
        if (e.playing && x > w - 40)
          setScrollX(Math.max(0, pos - (w * 0.15) / p)); // follow the playhead
        if (e.playing !== playingRef.current) {
          playingRef.current = e.playing;
          setPlaying(e.playing);
        }
        const lv = e.levels();
        for (const [id, el] of meters) {
          const l =
            id === "__master"
              ? lv.master
              : lv.tracks.get(id.startsWith("m:") ? id.slice(2) : id);
          if (!l) continue;
          const pct =
            l.peak <= 0
              ? 0
              : Math.max(
                  0,
                  Math.min(100, ((20 * Math.log10(l.peak) + 48) / 48) * 100),
                );
          if (el.dataset.orient === "v") el.style.height = `${pct}%`;
          else el.style.width = `${pct}%`;
          el.style.opacity = l.clip ? "1" : "0.9";
          el.dataset.clip = l.clip ? "1" : "";
        }
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [meters]);
  const meterRef = useCallback(
    (id: string) => (el: HTMLDivElement | null) => {
      if (el) meters.set(id, el);
      else meters.delete(id);
    },
    [meters],
  );

  // --- editing -------------------------------------------------------------------------------
  const edit = useCallback(
    (fn: (d: ProjectDoc) => ProjectDoc, group: string | null = null) =>
      dispatch({ type: "edit", fn, group }),
    [],
  );
  const seal = useCallback(() => dispatch({ type: "seal" }), []);
  const selectedIds = [...selected].filter((id) => findClip(doc, id));

  const transport = {
    toggle: () => {
      const e = engine.current;
      if (!e) return;
      if (e.playing) e.pause();
      else e.play();
    },
    stop: () => engine.current?.stop(),
    seek: (t: number, play: boolean) => {
      const e = engine.current;
      if (!e) return;
      e.seek(t);
      if (play && !e.playing) e.play(t);
    },
  };

  const actions = {
    split: () => {
      const t = position();
      const ids = selectedIds.length
        ? selectedIds
        : doc.tracks
            .filter((tr) => tr.id === selTrack)
            .flatMap((tr) => tr.clips.map((c) => c.id));
      edit((d) => splitAt(d, ids, t));
    },
    remove: () => {
      if (!selectedIds.length) return;
      edit((d) => deleteClips(d, selectedIds));
      setSelected(new Set());
    },
    copy: () => {
      clipboard.current = copyClips(doc, selectedIds);
      if (clipboard.current.length)
        setNotice(
          `Copied ${clipboard.current.length} clip${clipboard.current.length > 1 ? "s" : ""}.`,
        );
    },
    cut: () => {
      clipboard.current = copyClips(doc, selectedIds);
      actions.remove();
    },
    paste: () => {
      if (!clipboard.current.length) return;
      let ids: string[] = [];
      edit((d) => {
        const [out, newIds] = pasteClips(
          d,
          clipboard.current,
          position(),
          selTrack,
        );
        ids = newIds;
        return out;
      });
      queueMicrotask(() => setSelected(new Set(ids)));
    },
    duplicate: () => {
      const ids: string[] = [];
      edit((d) =>
        selectedIds.reduce((acc, id) => {
          const [out, nid] = duplicateClip(acc, id);
          if (nid) ids.push(nid);
          return out;
        }, d),
      );
      queueMicrotask(() => setSelected(new Set(ids)));
    },
  };

  // --- saving: autosave after a pause, Ctrl+S or the button; never overwrites a newer save ----
  const docRef = useRef(doc);
  const unsentRef = useRef<number[]>([]); // takes not on the server yet: warn before closing
  const uploadingRef = useRef(new Set<number>()); // takes uploading right now (review B-1)
  const [uploading, setUploading] = useState<number[]>([]);
  useLayoutEffect(() => {
    docRef.current = doc;
  }, [doc]);
  const api = useApi();
  const save = useSaveStudio(songId);
  const revision = useRef(initial.revision);
  const savedDoc = useRef<ProjectDoc>(doc);
  const [saveState, setSaveState] = useState<SaveState>("saved");
  const [saveError, setSaveError] = useState<string | null>(null);
  const conflictRevision = useRef<number | null>(null);
  const inflight = useRef<Promise<void> | null>(null);
  const retry = useRef<number | null>(null);
  const saveAgain = useRef<() => void>(() => {});
  const doSave = useCallback(async (): Promise<void> => {
    // One save at a time: wait for the one in flight, then save whatever changed meanwhile.
    while (inflight.current) await inflight.current;
    const current = docRef.current;
    if (current === savedDoc.current) return;
    if (retry.current) window.clearTimeout(retry.current);
    const run = (async () => {
      setSaveState("saving");
      try {
        const out = await save.mutateAsync({
          projectId: initial.id,
          revision: revision.current,
          data: current,
        });
        revision.current = out.revision;
        savedDoc.current = current;
        setSaveError(null);
        setSaveState(docRef.current === current ? "saved" : "dirty");
        if (docRef.current !== current)
          retry.current = window.setTimeout(() => saveAgain.current(), 600);
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          // Maybe our own earlier save landed and only its answer was lost (a tunnel blip):
          // then the server holds exactly this document and its revision is simply newer.
          try {
            const server = unwrap(
              await api.GET("/v1/studio/{project_id}", {
                params: { path: { project_id: initial.id } },
              }),
            );
            if (
              JSON.stringify(normalize(server.data)) ===
              JSON.stringify(normalize(current))
            ) {
              revision.current = server.revision;
              savedDoc.current = current;
              setSaveState(docRef.current === current ? "saved" : "dirty");
              return;
            }
            conflictRevision.current = server.revision;
          } catch {
            /* can't tell: show the conflict */
          }
          setSaveState("conflict");
        } else {
          setSaveError(
            err instanceof Error ? err.message : "the server didn’t answer",
          );
          setSaveState("error");
          probeNow.current(); // is it the connection? the banner says so
          retry.current = window.setTimeout(() => saveAgain.current(), 8000); // a real retry
        }
      }
    })();
    inflight.current = run;
    try {
      await run;
    } finally {
      inflight.current = null;
    }
  }, [api, initial.id, save, setSaveState, setSaveError]);
  useEffect(() => {
    saveAgain.current = () => void doSave();
  }, [doSave]);
  const wasOnline = useRef(true);
  useEffect(() => {
    // Back online: save what changed meanwhile.
    if (online && !wasOnline.current) saveAgain.current();
    wasOnline.current = online;
  }, [online]);
  useEffect(() => {
    if (doc === savedDoc.current) {
      setSaveState((s) => (s === "dirty" ? "saved" : s));
      return;
    }
    setSaveState((s) => (s === "conflict" ? s : "dirty"));
    const t = setTimeout(() => void doSave(), 1500);
    return () => clearTimeout(t);
  }, [doc, doSave]);
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      // Unsaved edits, a take still missing on the server, or one still uploading: ask before leaving.
      if (docRef.current !== savedDoc.current || unsentRef.current.length || uploadingRef.current.size)
        e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    const projectId = initial.id;
    return () => {
      window.removeEventListener("beforeunload", warn);
      // Leaving the Studio inside the app (a link) unmounts it: send the last edits on the way out.
      // After any save in flight, so it carries the newest revision (personal mode: no token).
      void (inflight.current ?? Promise.resolve()).finally(() => {
        if (docRef.current === savedDoc.current) return;
        const body = JSON.stringify({
          revision: revision.current,
          data: docRef.current,
        });
        const small = new Blob([body]).size < 60_000; // keepalive bodies are limited to 64 KB
        void fetch(`${API_URL}/v1/studio/${projectId}`, {
          method: "PUT",
          keepalive: small,
          headers: { "Content-Type": "application/json" },
          body,
        }).catch(() => {});
      });
    };
  }, [initial.id]);

  // --- keyboard ----------------------------------------------------------------------------
  const loopAtPlayhead = () => {
    if (doc.loop.end - doc.loop.start < 0.05) {
      const step = (doc.bpm ? (240 / doc.bpm) * 2 : 8) as number;
      const t = position();
      edit((d) => setLoop(d, { enabled: true, start: t, end: t + step }));
    } else edit((d) => setLoop(d, { enabled: !d.loop.enabled }));
  };
  const keyMore = {
    loop: loopAtPlayhead,
    zoom: (f: number) => scrollBy(0, { factor: f, atSeconds: position() }),
    seek: (t: number) => transport.seek(t, false),
    end: () => transport.seek(endOf(docRef.current), false),
  };
  const keyActions = useRef({
    ...actions,
    ...keyMore,
    toggle: transport.toggle,
    save: doSave,
  });
  useEffect(() => {
    keyActions.current = { ...actions, ...keyMore, toggle: transport.toggle, save: doSave };
  });
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target instanceof Element ? e.target : null;
      // Typing fields keep their keys. A slider, checkbox or radio keeps only what it uses itself
      // (arrows, Home/End, Space on a box): the Studio's shortcuts still work after touching one.
      const input = el instanceof HTMLInputElement ? el : null;
      const typing = el?.closest("textarea, select, [contenteditable]") || (input && !["range", "checkbox", "radio", "button"].includes(input.type));
      if (typing) return;
      if (input?.type === "range" && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"].includes(e.key)) return;
      if ((input?.type === "checkbox" || input?.type === "radio") && e.key === " ") return;
      if (document.querySelector("dialog[open]")) return; // a dialog is open: its keys are its own
      const mod = e.ctrlKey || e.metaKey;
      if (e.key === "?" && !mod) {
        e.preventDefault();
        setShortcuts(true);
        return;
      }
      const k = e.key.toLowerCase();
      const a = keyActions.current;
      if (e.key === " " && !mod) {
        // Space plays even after clicking a button (Mute, Solo…): it never presses that button again.
        if (el?.closest("[role=menuitem], a")) return;
        e.preventDefault();
        // During a take Space stops it (and keeps it), as in any recorder.
        if (recActive.current) recStop.current?.();
        else a.toggle();
      } else if (mod && k === "z") {
        e.preventDefault();
        dispatch({ type: e.shiftKey ? "redo" : "undo" });
      } else if (mod && k === "y") {
        e.preventDefault();
        dispatch({ type: "redo" });
      } else if (mod && k === "c") a.copy();
      else if (mod && k === "x") a.cut();
      else if (mod && k === "v") a.paste();
      else if (mod && k === "d") {
        e.preventDefault();
        a.duplicate();
      } else if (mod && k === "s") {
        e.preventDefault();
        void a.save();
      } else if (!mod && k === "s") a.split();
      else if (!mod && k === "l") a.loop();
      else if (!mod && (e.key === "=" || e.key === "+")) a.zoom(1.5);
      else if (!mod && e.key === "-") a.zoom(1 / 1.5);
      else if (!mod && e.key === "Home" && !el?.closest("[role=slider], [data-testid=clip]")) {
        e.preventDefault();
        a.seek(0);
      } else if (!mod && e.key === "End" && !el?.closest("[role=slider], [data-testid=clip]")) {
        e.preventDefault();
        a.end();
      }
      else if (e.key === "Delete" || e.key === "Backspace") a.remove();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Leaving by a link inside the app (Back, the rail, Mix edits by chat) unmounts the Studio,
  // which would drop a take being recorded or still uploading; beforeunload doesn't see it
  // (final review B-1). Such clicks are held back with a message instead.
  useEffect(() => {
    const guard = (e: MouseEvent) => {
      const a = e.target instanceof Element ? e.target.closest("a[href]") : null;
      if (!a || a.hasAttribute("download")) return;
      const why = recActive.current ? "Stop recording first." : uploadingRef.current.size ? "Wait a moment: a take is still uploading." : null;
      if (!why) return;
      e.preventDefault();
      e.stopPropagation();
      setNotice(why);
    };
    document.addEventListener("click", guard, true);
    return () => document.removeEventListener("click", guard, true);
  }, []);

  // --- recording (Phase 3) -------------------------------------------------------------------
  const upload = useUploadRecording();
  // A take whose upload failed is kept here (never thrown away) with Retry and Download.
  const [unsent, setUnsent] = useState<{ r: RecordingResult; error: string }[]>(
    [],
  );
  useEffect(() => {
    unsentRef.current = unsent.map((u) => u.r.take);
  }, [unsent]);
  const onRecorded = useCallback(
    async (r: RecordingResult) => {
      if (uploadingRef.current.has(r.take)) return; // already on its way (a double click on Retry)
      uploadingRef.current.add(r.take);
      setUploading([...uploadingRef.current]);
      try {
        const asset = await upload.mutateAsync({
          projectId: initial.id,
          wav: r.wav,
          take: r.take,
        });
        engine.current?.put(asset.id, r.buffer);
        queue.done(asset.id);
        setPeaks((m) => new Map(m).set(asset.id, peaksOf(r.buffer)));
        setDurations((m) => new Map(m).set(asset.id, r.buffer.duration));
        setAssets((m) => new Map(m).set(asset.id, asset));
        edit((d) => r.place(d, asset.id));
        setUnsent((l) => l.filter((x) => x.r !== r));
        setNotice(`Take ${r.take} saved (${clock(r.buffer.duration, false)}).`);
      } catch (err) {
        const error = err instanceof Error ? err.message : "upload failed";
        setUnsent((l) => [...l.filter((x) => x.r !== r), { r, error }]);
      } finally {
        uploadingRef.current.delete(r.take);
        setUploading([...uploadingRef.current]);
      }
    },
    [edit, initial.id, upload, queue, setNotice],
  );

  // --- jobs (processing, export) -------------------------------------------------------------
  const jobs = useStudioJobs();
  const addAssets = useCallback(
    (more: StudioAsset[]) =>
      setAssets((m) => new Map([...m, ...more.map((a) => [a.id, a] as const)])),
    [],
  );
  const saveNow = useCallback(async () => {
    await doSave(); // waits for a save already in flight, then saves what's left
    return docRef.current === savedDoc.current;
  }, [doSave]);

  // --- render ------------------------------------------------------------------------------
  const menuFor = (clipId: string): MenuItem[] => {
    const f = findClip(doc, clipId);
    const isVocal = f?.track.kind === "vocal";
    const open = (fn: () => void) => () => {
      setSelected(new Set([clipId]));
      fn();
    };
    return [
      { label: "Edit…", onSelect: open(() => setPanel("clip")) },
      // These run on a click (not during render); the compiler can't see that through the menu.
      {
        label: "Split at playhead",
        hint: "S",
        // The position is read at the click, not later inside the edit.
        onSelect: () => {
          const t = position();
          edit((d) => splitAt(d, [clipId], t));
        },
      },
      { label: "Duplicate", hint: "Ctrl+D", onSelect: actions.duplicate },
      { label: "Copy", hint: "Ctrl+C", onSelect: actions.copy },
      { label: "Rename…", onSelect: open(() => setPanel("clip")) },
      { label: "Adjust volume…", onSelect: open(() => setPanel("clip")) },
      {
        label: "Fade in (0.5 s)",
        onSelect: () => edit((d) => setClip(d, clipId, { fade_in: 0.5 })),
      },
      {
        label: "Fade out (0.5 s)",
        onSelect: () => edit((d) => setClip(d, clipId, { fade_out: 0.5 })),
      },
      {
        label: "Apply effects…",
        onSelect: () =>
          f ? (setFxTrack(f.track.id), setMixerOpen(true)) : undefined,
      },
      { label: "sep1", onSelect: () => {}, separator: true },
      {
        label: "Clean vocals",
        hint: "DSP",
        onSelect: open(
          () => (
            setAutoRun({ op: "clean", nonce: Date.now() }),
            setPanel("clip")
          ),
        ),
        disabled: !isVocal && f?.track.kind !== "ai_vocal",
      },
      {
        label: "Enhance vocals",
        hint: "DSP",
        onSelect: open(
          () => (
            setAutoRun({ op: "enhance", nonce: Date.now() }),
            setPanel("clip")
          ),
        ),
        disabled: !isVocal && f?.track.kind !== "ai_vocal",
      },
      {
        label: "AI Mix vocal with instrumental",
        hint: "AI or DSP",
        onSelect: open(
          () => (
            setAutoRun({ op: "ai_mix", nonce: Date.now() }),
            setPanel("clip")
          ),
        ),
        disabled: !isVocal && f?.track.kind !== "ai_vocal",
      },
      {
        label: "AI Master recording",
        hint: "DSP",
        onSelect: open(
          () => (
            setAutoRun({ op: "ai_master", nonce: Date.now() }),
            setPanel("clip")
          ),
        ),
        disabled: !isVocal && f?.track.kind !== "ai_vocal",
      },
      { label: "sep2", onSelect: () => {}, separator: true },
      {
        label: "Delete",
        hint: "Del",
        danger: true,
        onSelect: () => edit((d) => deleteClips(d, [clipId])),
      },
    ];
  };

  const stemsBanner =
    initial.stems === "missing" ||
    (initial.stems === "mock" &&
      !doc.tracks.some(
        (t) => t.kind === "instrumental" || t.kind === "ai_vocal",
      )) ? (
      <span>
        {initial.stems_note}{" "}
        <SeparateButton
          projectId={initial.id}
          available={initial.separation_available}
          jobs={jobs}
          onStems={(more) => {
            addAssets(more.assets);
            edit((d) => stemTracks(d, more.assets));
            setNotice(more.note);
          }}
        />
      </span>
    ) : initial.stems === "mock" && doc.tracks.some((t) => t.clips.some((c) => assets.get(c.asset_id)?.separator === "mock")) ? (
      <span>
        Test stems (development mode): each is the whole mix at half volume, not a real separation.
      </span>
    ) : null;

  const selClip =
    selectedIds.length === 1 ? findClip(doc, selectedIds[0]) : null;
  const total = Math.max(endOf(doc), 1);

  return (
    <div
      className="flex h-full min-h-0 flex-col bg-surface-1 text-n1 outline-none max-[1100px]:pb-[76px]"
      data-testid="studio"
      tabIndex={-1}
    >
      <h1 className="sr-only">Studio: {doc.title}</h1>
      <Toolbar
        title={doc.title}
        backHref={`/songs/${songId}`}
        playing={playing}
        recording={recState.active}
        recordSeconds={recState.seconds}
        looping={doc.loop.enabled}
        timeRef={timeRef}
        duration={total}
        bpm={doc.bpm}
        timeSignature={doc.time_signature}
        masterDb={doc.master.volume_db}
        canUndo={h.past.length > 0}
        canRedo={h.future.length > 0}
        save={saveState}
        onPlay={transport.toggle}
        onStop={transport.stop}
        onRewind={() => transport.seek(0, false)}
        onRecord={() => (recActive.current ? recStop.current?.() : setPanel((p) => (p === "record" ? "none" : "record")))}
        onLoop={loopAtPlayhead}
        onMaster={(v) =>
          edit(
            (d) => setMaster(d, { volume_db: v <= -40 ? -60 : v }),
            "master-vol",
          )
        }
        onMasterEnd={seal}
        onUndo={() => dispatch({ type: "undo" })}
        onRedo={() => dispatch({ type: "redo" })}
        onZoom={(f) => scrollBy(0, { factor: f, atSeconds: position() })}
        onSave={() => void doSave()}
        onSettings={() =>
          setPanel((p) => (p === "settings" ? "none" : "settings"))
        }
        onExport={() => setPanel("export")}
        onHelp={() => setShortcuts(true)}
      />
      <StudioHint onShortcuts={() => setShortcuts(true)} />

      <div className="flex h-11 shrink-0 items-center gap-1.5 overflow-x-auto border-b border-n6 bg-surface-2 px-3 text-ui whitespace-nowrap">
        <Button variant="tool" size="sm" onClick={actions.split} title="Split at the playhead (S)">
          <Scissors aria-hidden /> Split
        </Button>
        <Button
          variant="tool"
          size="sm"
          title="Add an empty vocal track"
          onClick={() => {
            const t = newTrack(
              `Vocals ${doc.tracks.filter((x) => x.kind === "vocal").length + 1}`,
              "vocal",
            );
            edit((d) => addTrack(d, t));
            setSelTrack(t.id);
          }}
        >
          <Plus aria-hidden /> Add track
        </Button>
        {/* The recording panel (input, count-in, takes). One red Record button only: the
            transport's (D-184); this one is a plain tool. */}
        <Button variant="tool" size="sm" onClick={() => setPanel("record")} data-testid="open-record" title="Open the recording panel: input, count-in, takes" aria-pressed={panel === "record"}>
          <Microphone aria-hidden /> Recording panel
        </Button>
        <label
          className="ml-3 flex min-h-6 cursor-pointer items-center gap-1.5 text-n2"
          title={
            doc.bpm
              ? "Snap clips to the grid (hold Alt while dragging to place freely)"
              : "The song has no tempo, so there is no grid"
          }
        >
          <input
            type="checkbox"
            checked={doc.snap && !!doc.bpm}
            disabled={!doc.bpm}
            onChange={(e) => {
              const checked = e.currentTarget.checked;
              edit((d) => ({ ...d, snap: checked }));
            }}
            className="accent-inst"
          />
          Snap
        </label>
        <select
          aria-label="Grid"
          value={doc.grid}
          disabled={!doc.bpm}
          onChange={(e) => {
            const value = e.currentTarget.value;
            edit((d) => ({ ...d, grid: value as ProjectDoc["grid"] }));
          }}
          className="h-8 cursor-pointer rounded-md border border-n5 bg-n8 px-2 text-n1 hover:border-n4 disabled:opacity-40"
        >
          {["1/1", "1/2", "1/4", "1/8", "1/16"].map((g) => (
            <option key={g} value={g}>
              Grid {g}
            </option>
          ))}
        </select>
        {loadingCount > 0 && (
          <span
            className="ml-3 flex items-center gap-2 text-caption text-n3"
            role="status"
            data-testid="audio-loading"
          >
            <span
              className="relative h-1 w-20 overflow-hidden rounded-full bg-n6"
              aria-hidden
            >
              <span
                className="absolute inset-y-0 left-0 rounded-full bg-inst transition-[width] duration-200"
                style={{ width: `${Math.round(loadProgress * 100)}%` }}
              />
            </span>
            Loading audio:{" "}
            {neededLoads.length - loadingCount - loadErrors.length} of{" "}
            {neededLoads.length} ready
          </span>
        )}
        {loadErrors.length > 0 && (
          <span
            className="ml-3 flex items-center gap-2 text-caption text-alert"
            role="alert"
          >
            Couldn’t load: {loadErrors.join(", ")}
            <Button
              variant="outline"
              size="xs"
              className="rounded-md"
              onClick={() =>
                needed.forEach((id) =>
                  loads.get(id)?.status === "error" && assets.get(id)
                    ? queue.retry(assets.get(id)!)
                    : undefined,
                )
              }
            >
              Try again
            </Button>
          </span>
        )}
        {notice && (
          <span className="ml-auto flex max-w-[45%] items-center gap-1 text-caption text-n2">
            <span role="status" className="truncate" title={notice}>
              {notice}
            </span>
            <button type="button" aria-label="Dismiss the message" title="Dismiss" className="grid size-6 shrink-0 place-items-center rounded hover:bg-n6" onClick={() => setNotice(null)}>
              ×
            </button>
          </span>
        )}
        <Link
          href={`/songs/${songId}/studio/edits`}
          title="Ask for mix edits in words (AI-assisted)"
          className={`${notice ? "" : "ml-auto"} inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md px-3 text-small text-n2 transition-colors duration-(--duration-fast) hover:bg-n6 hover:text-n1`}
        >
          <ChatCircleText aria-hidden size={16} /> Chat edits
        </Link>
      </div>

      {!online && (
        <Banner tone="warn" compact className="shrink-0 border-x-0 border-t-0">
          No connection to your server. Playback and editing go on; your edits are kept here and saved as soon as it is back.
        </Banner>
      )}
      {saveState === "conflict" && (
        <Banner
          tone="error"
          compact
          className="shrink-0 border-x-0 border-t-0"
          actions={
            <>
              <Button variant="outline" size="xs" className="rounded-md" onClick={() => window.location.reload()}>
                Load the saved version
              </Button>
              <Button
                variant="outline"
                size="xs"
                className="rounded-md"
                onClick={() => {
                  if (conflictRevision.current !== null) revision.current = conflictRevision.current;
                  setSaveState("dirty");
                  void doSave();
                }}
              >
                Keep my version
              </Button>
            </>
          }
        >
          This project was saved from another tab or window since you opened it. Nothing is overwritten until you choose.
        </Banner>
      )}
      {saveState === "error" && saveError && (
        <Banner tone="error" compact className="shrink-0 border-x-0 border-t-0">
          Not saved: {saveError}. OMU tries again in a few seconds; your edits stay here meanwhile.
        </Banner>
      )}
      {uploading.length > 0 && (
        <Banner tone="info" compact className="shrink-0 border-x-0 border-t-0">
          Uploading take {uploading.join(", ")} to your server… Keep this page open until it is saved.
        </Banner>
      )}
      {unsent.map(({ r, error }) => (
        <Banner
          key={r.take}
          tone="error"
          compact
          className="shrink-0 border-x-0 border-t-0"
          actions={
            <>
              <Button variant="outline" size="xs" className="rounded-md" onClick={() => void onRecorded(r)}>
                Retry upload
              </Button>
              <Button variant="outline" size="xs" className="rounded-md" onClick={() => saveBlob(r.wav, `take-${r.take}.wav`)}>
                Download WAV
              </Button>
            </>
          }
        >
          Take {r.take} ({clock(r.buffer.duration, false)}) isn’t on the server yet: {error}. It is kept here until it is.
        </Banner>
      ))}
      {stemsBanner && (
        <Banner tone="warn" compact className="shrink-0 border-x-0 border-t-0">
          {stemsBanner}
        </Banner>
      )}
      {initial.current_version_id && initial.source_version_id && initial.current_version_id !== initial.source_version_id && (
        <Banner tone="info" compact className="shrink-0 border-x-0 border-t-0">
          This project was opened from an earlier version of the song. Its audio stays as it was; the newer version isn’t added automatically.
        </Banner>
      )}

      <div className="flex min-h-0 flex-1">
        <div
          ref={lanesBox}
          className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto"
        >
          <div className="flex min-h-full">
            <div
              className="shrink-0 border-r border-n6"
              style={{ width: headerW }}
            >
              <div className="flex h-8 items-center justify-between border-b border-n6 bg-surface-2 px-3 text-caption text-n3">
                <span className="label">Tracks</span>
                <span>{doc.tracks.length}</span>
              </div>
              {doc.tracks.map((t, i) => (
                <TrackHeader
                  key={t.id}
                  track={t}
                  compact={compact}
                  index={i}
                  count={doc.tracks.length}
                  selected={selTrack === t.id}
                  onSelect={() => setSelTrack(t.id)}
                  onChange={(patch, group) =>
                    edit((d) => setTrack(d, t.id, patch), group)
                  }
                  onGestureEnd={seal}
                  onMove={(delta) => edit((d) => moveTrack(d, t.id, delta))}
                  onDelete={() => {
                    if (t.clips.length) setConfirmDelete({ id: t.id, name: t.name, clips: t.clips.length });
                    else edit((d) => deleteTrack(d, t.id));
                  }}
                  onEffects={() => {
                    setFxTrack(t.id);
                    setMixerOpen(true);
                  }}
                  meterRef={meterRef(t.id)}
                />
              ))}
              <button
                type="button"
                className="flex w-full items-center gap-2 px-4 py-3 text-left text-ui text-n3 transition-colors duration-(--duration-fast) hover:bg-n7 hover:text-n1"
                onClick={() => {
                  const t = newTrack(
                    `Vocals ${doc.tracks.filter((x) => x.kind === "vocal").length + 1}`,
                    "vocal",
                  );
                  edit((d) => addTrack(d, t));
                }}
              >
                <Plus aria-hidden size={14} /> Add track
              </button>
            </div>
            <Timeline
              doc={doc}
              pps={pps}
              scrollX={scrollX}
              width={width}
              selected={selected}
              peaks={peaks}
              loads={loads}
              durations={durations}
              playheadRef={playheadRef}
              onEdit={edit}
              base={() => doc}
              onGestureEnd={seal}
              onSeek={transport.seek}
              position={position}
              onSelect={(ids, additive) =>
                setSelected((s) => {
                  if (!additive) return new Set(ids);
                  const n = new Set(s);
                  for (const id of ids) {
                    if (n.has(id)) n.delete(id);
                    else n.add(id);
                  }
                  return n;
                })
              }
              onContextMenu={(clipId, x, y) => setMenu({ clipId, x, y })}
              onLoop={(a, b) =>
                edit(
                  (d) => setLoop(d, { enabled: true, start: a, end: b }),
                  "loop",
                )
              }
              onScroll={scrollBy}
              recording={
                recState.active
                  ? {
                      trackId: recState.trackId,
                      start: recState.start,
                      length: recState.seconds,
                    }
                  : null
              }
            />
          </div>
        </div>

        {panel === "record" && engineObj && (
          <RecordPanel
            engine={engineObj}
            doc={doc}
            edit={edit}
            onClose={() => setPanel("none")}
            onRecorded={onRecorded}
            onState={(st) => {
              recActive.current = st.active;
              setRecState(st);
            }}
            registerStop={(fn) => (recStop.current = fn)}
            position={position}
            playing={playing}
          />
        )}
        {panel === "clip" && selClip && (
          <ClipPanel
            key={selClip.clip.id}
            autoRun={autoRun}
            onAutoRunDone={() => setAutoRun(null)}
            doc={doc}
            trackId={selClip.track.id}
            clip={selClip.clip}
            edit={edit}
            seal={seal}
            projectId={initial.id}
            jobs={jobs}
            saveNow={saveNow}
            onAssets={(more) => addAssets(more)}
            onNotice={setNotice}
            onClose={() => setPanel("none")}
          />
        )}
        {panel === "settings" && (
          <aside
            aria-label="Settings"
            className="w-80 shrink-0 overflow-y-auto border-l border-n6 bg-surface-2 p-4 text-ui"
          >
            <h2 className="mb-3 font-semibold">Settings</h2>
            <label className="mb-1 block text-n2" htmlFor="latency">
              Recording offset: {Math.round(doc.latency_ms)} ms
            </label>
            <input
              id="latency"
              type="range"
              min={-300}
              max={300}
              step={1}
              value={doc.latency_ms}
              onChange={(e) => {
                const value = e.currentTarget.value;
                edit((d) => ({ ...d, latency_ms: Number(value) }), "latency");
              }}
              onPointerUp={seal}
              className="daw-range w-full"
            />
            <p className="mt-2 text-caption text-n3">
              Browser recording is never zero-latency. If your takes land late,
              raise this; if early, lower it. It moves each new take by this
              much when it is placed.
            </p>
            <p className="mt-4 text-caption text-n3">
              Tempo {doc.bpm ? `${Math.round(doc.bpm)} BPM` : "unknown"},{" "}
              {doc.time_signature.join("/")}
              {doc.key ? `, ${doc.key}` : ""}. From the song’s plan.
            </p>
          </aside>
        )}
      </div>

      <div className="shrink-0 border-t border-n6 bg-surface-1">
        {mixerOpen && (
          <div
            role="separator"
            aria-orientation="horizontal"
            aria-label="Resize the mixer (drag, or arrow keys)"
            aria-valuemin={180}
            aria-valuemax={520}
            aria-valuenow={mixerH}
            tabIndex={0}
            data-testid="mixer-resize"
            className="relative z-10 h-1.5 cursor-row-resize bg-n7 outline-none after:absolute after:inset-x-0 after:-inset-y-[9px] hover:bg-inst/40 focus-visible:bg-inst/60"
            onPointerDown={(e) => {
              e.currentTarget.setPointerCapture(e.pointerId);
              mixerDrag.current = { y: e.clientY, h: mixerH };
            }}
            onPointerMove={(e) => {
              const d = mixerDrag.current;
              if (d)
                setMixerH(
                  Math.min(520, Math.max(180, d.h + (d.y - e.clientY))),
                );
            }}
            onPointerUp={() => (mixerDrag.current = null)}
            onKeyDown={(e) => {
              if (e.key === "ArrowUp") setMixerH((h) => Math.min(520, h + 20));
              if (e.key === "ArrowDown")
                setMixerH((h) => Math.max(180, h - 20));
            }}
          />
        )}
        <button
          type="button"
          className="flex h-7 w-full items-center gap-2 px-3 text-caption text-n3 hover:text-n1"
          onClick={() => setMixerOpen((o) => !o)}
          aria-expanded={mixerOpen}
        >
          {mixerOpen ? (
            <CaretDown aria-hidden size={12} />
          ) : (
            <CaretUp aria-hidden size={12} />
          )}{" "}
          Mixer
        </button>
        {mixerOpen && (
          <Mixer
            doc={doc}
            edit={edit}
            seal={seal}
            meterRef={meterRef}
            fxTrack={fxTrack ?? selTrack}
            onFxTrack={setFxTrack}
            height={mixerH}
          />
        )}
      </div>

      {menu && (
        <ContextMenu
          x={menu.x}
          y={menu.y}
          items={menuFor(menu.clipId)}
          onClose={() => setMenu(null)}
        />
      )}
      {shortcuts && <ShortcutsDialog onClose={() => setShortcuts(false)} />}
      {confirmDelete && (
        <ConfirmDialog
          title={`Delete “${confirmDelete.name}”?`}
          confirm="Delete track"
          danger
          onCancel={() => setConfirmDelete(null)}
          onConfirm={() => {
            const id = confirmDelete.id;
            setConfirmDelete(null);
            edit((d) => deleteTrack(d, id));
          }}
        >
          The track and its {confirmDelete.clips} clip{confirmDelete.clips > 1 ? "s" : ""} go. Undo (Ctrl+Z) brings them back; recordings stay on your server.
        </ConfirmDialog>
      )}
      {panel === "export" && (
        <ExportDialog
          projectId={initial.id}
          jobs={jobs}
          saveNow={saveNow}
          onClose={() => setPanel("none")}
        />
      )}
      <style>{`[data-clip="1"]{background:#ff3b3b!important}`}</style>
      <span hidden data-testid="kind-colors">
        {Object.keys(KIND_COLOR).length}
      </span>
      <span hidden>{TRACK_H}</span>
    </div>
  );
}

function SeparateButton({
  projectId,
  available,
  jobs,
  onStems,
}: {
  projectId: string;
  available: boolean;
  jobs: ReturnType<typeof useStudioJobs>;
  onStems: (r: { assets: StudioAsset[]; note: string }) => void;
}) {
  const [state, setState] = useState<"idle" | "busy" | "error">("idle");
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <>
      <button
        type="button"
        disabled={!available || state === "busy"}
        title={
          available
            ? "Separate the song into vocals, drums, bass and other"
            : "Needs a GPU session: start one, then reopen the Studio"
        }
        className="ml-1 rounded-md border border-current px-2 py-0.5 font-semibold disabled:opacity-50"
        onClick={async () => {
          setState("busy");
          try {
            const job = await jobs.run(projectId, "separate", {});
            if (job.status !== "done")
              throw new Error(job.error ?? "separation failed");
            onStems({
              assets: Object.values(job.assets ?? {}),
              note: "Stems separated: they are new tracks; the original mix is kept.",
            });
            setState("idle");
          } catch (err) {
            setState("error");
            setMsg(err instanceof Error ? err.message : "separation failed");
          }
        }}
      >
        {state === "busy" ? "Separating…" : "Separate stems"}
      </button>
      {msg && <span className="ml-1 text-alert">{msg}</span>}
    </>
  );
}

const STEM_TRACK: Record<string, [string, "ai_vocal" | "instrumental"]> = {
  vocals: ["AI Vocals", "ai_vocal"],
  drums: ["Drums", "instrumental"],
  bass: ["Bass", "instrumental"],
  other: ["Other instruments", "instrumental"],
};

/** New tracks for freshly separated stems, at 0 s, before the original mix, which is muted so
 * the song isn't heard twice (it stays for comparison). */
function stemTracks(doc: ProjectDoc, stems: StudioAsset[]): ProjectDoc {
  let out: ProjectDoc = stems.length
    ? {
        ...doc,
        tracks: doc.tracks.map((t) =>
          t.kind === "mix" ? { ...t, mute: true } : t,
        ),
      }
    : doc;
  for (const a of stems) {
    const [name, kind] = STEM_TRACK[a.stem_name ?? ""] ?? [
      a.label,
      "instrumental",
    ];
    const t = {
      ...newTrack(name, kind),
      source_note:
        a.separator === "demucs"
          ? "Separated in the Studio (Demucs)."
          : `Separated in the Studio (${a.separator ?? "unknown"}).`,
    };
    t.clips = [
      {
        id: uid(),
        asset_id: a.id,
        name,
        start: 0,
        offset: 0,
        duration: a.duration_s ?? 1,
        gain_db: 0,
        fade_in: 0,
        fade_out: 0,
        versions: [],
        active_version: null,
        intensity: 1,
        take: null,
      },
    ];
    out = { ...out, tracks: [t, ...out.tracks] };
  }
  return out;
}

/** The audio a project plays, in the order to load it: the clips of tracks you hear first (the
 * Original mix ahead of the rest when it plays), then muted tracks; each asset once. */
function loadOrder(doc: ProjectDoc): string[] {
  const audible = audibleTrackIds(doc);
  const rank = (t: ProjectDoc["tracks"][number]) =>
    (audible.has(t.id) ? 0 : 2) + (t.kind === "mix" ? 0 : 1);
  const tracks = [...doc.tracks].sort((a, b) => rank(a) - rank(b));
  const out: string[] = [];
  for (const t of tracks)
    for (const c of t.clips) {
      const version = c.versions.find((v) => v.id === c.active_version);
      for (const id of [c.asset_id, ...(version ? [version.asset_id] : [])])
        if (!out.includes(id)) out.push(id);
    }
  return out;
}

/** Save a blob as a file. The object URL lives only for the click (one made during render
 * would never be freed). */
function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
