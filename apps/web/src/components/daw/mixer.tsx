"use client";

import { Plus, Power, Trash } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ContextMenu } from "./context-menu";
import { EFFECTS, EFFECT_ORDER, makeEffect, param } from "@/lib/daw/effects";
import {
  setEffects,
  setMaster,
  setTrack,
  type Effect,

  type ProjectDoc,
  type Track,
} from "@/lib/daw/model";
import { KIND_COLOR } from "./theme";

type Edit = (fn: (d: ProjectDoc) => ProjectDoc, group?: string | null) => void;

function Strip({
  track,
  edit,
  seal,
  meterRef,
  active,
  onFx,
}: {
  track: Track;
  edit: Edit;
  seal: () => void;
  meterRef: (el: HTMLDivElement | null) => void;
  active: boolean;
  onFx: () => void;
}) {
  const color = KIND_COLOR[track.kind];
  return (
    <div
      data-testid="mixer-strip"
      className={`flex w-[84px] shrink-0 flex-col items-center gap-[5px] rounded-md border px-1.5 py-2 ${active ? "border-n4 bg-n7" : "border-n6 bg-surface-1"}`}
    >
      <input
        type="range"
        aria-label={`${track.name} pan (mixer)`}
        aria-valuetext={track.pan === 0 ? "centre" : `${Math.round(Math.abs(track.pan) * 100)} percent ${track.pan < 0 ? "left" : "right"}`}
        min={-1}
        max={1}
        step={0.05}
        value={track.pan}
        onChange={(e) => {
          const v = Number(e.currentTarget.value);
          edit((d) => setTrack(d, track.id, { pan: v }), `mpan:${track.id}`);
        }}
        onDoubleClick={() => edit((d) => setTrack(d, track.id, { pan: 0 }))}
        onPointerUp={seal}
        className="daw-range w-16 shrink-0"
        style={{ ["--daw-accent" as string]: "#cfd8e3" }}
        title={
          track.pan === 0
            ? "Pan: centre"
            : `Pan ${Math.round(Math.abs(track.pan) * 100)} ${track.pan < 0 ? "L" : "R"}`
        }
      />
      <div className="flex h-[6.5rem] items-stretch gap-1.5">
        <input
          type="range"
          aria-label={`${track.name} fader`}
          aria-valuetext={track.volume_db <= -60 ? "silent" : `${track.volume_db > 0 ? "+" : ""}${track.volume_db.toFixed(1)} dB`}
          onKeyUp={seal}
          min={-40}
          max={6}
          step={0.5}
          value={Math.max(-40, track.volume_db)}
          onChange={(e) => {
            const v = Number(e.currentTarget.value);
            edit(
              (d) => setTrack(d, track.id, { volume_db: v <= -40 ? -60 : v }),
              `mvol:${track.id}`,
            );
          }}
          onPointerUp={seal}
          className="daw-range daw-fader"
          style={{ ["--daw-accent" as string]: color.main }}
        />
        <div
          aria-hidden
          className="relative w-2 overflow-hidden rounded-sm bg-n6"
        >
          <div
            ref={meterRef}
            data-orient="v"
            className="absolute bottom-0 w-full rounded-sm bg-gradient-to-t from-inst via-warn to-rec"
            style={{ height: 0 }}
          />
        </div>
      </div>
      <span className="text-caption text-n3 tabular-nums">
        {track.volume_db <= -60 ? "-∞" : `${track.volume_db.toFixed(1)}`} dB
      </span>
      <div className="flex gap-1">
        <button
          type="button"
          aria-pressed={track.mute}
          aria-label={`Mute ${track.name} (mixer)`}
          onClick={() =>
            edit((d) => setTrack(d, track.id, { mute: !track.mute }))
          }
          className={`h-6 w-7 rounded-sm text-caption font-bold transition-colors duration-(--duration-fast) ${track.mute ? "bg-warn text-black" : "border border-n5 text-n2 hover:border-n4 hover:text-n1"}`}
        >
          M
        </button>
        <button
          type="button"
          aria-pressed={track.solo}
          aria-label={`Solo ${track.name} (mixer)`}
          onClick={() =>
            edit((d) => setTrack(d, track.id, { solo: !track.solo }))
          }
          className={`h-6 w-7 rounded-sm text-caption font-bold transition-colors duration-(--duration-fast) ${track.solo ? "text-black" : "border border-n5 text-n2 hover:border-n4 hover:text-n1"}`}
          style={track.solo ? { background: color.main } : undefined}
        >
          S
        </button>
      </div>
      <button
        type="button"
        onClick={onFx}
        aria-label={`Effects on ${track.name}${track.effects.some((e) => e.enabled) ? `: ${track.effects.filter((e) => e.enabled).length} on` : ""}`}
        aria-pressed={active}
        className={`h-6 w-full shrink-0 rounded-sm px-1 text-caption ${track.effects.some((e) => e.enabled) ? "text-inst" : "text-n3"} hover:bg-n6`}
      >
        FX {track.effects.filter((e) => e.enabled).length || ""}
      </button>
      <span
        className="w-full truncate text-center text-caption font-medium"
        style={{ color: color.main }}
        title={track.name}
      >
        {track.name}
      </span>
    </div>
  );
}

/** The EQ's response, drawn from real Web Audio filters with the same settings the effect uses. */
function EqCurve({ fx }: { fx: Effect }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c || typeof OfflineAudioContext === "undefined") return;
    const ctx = new OfflineAudioContext(1, 128, 48000);
    const filters: BiquadFilterNode[] = [];
    const mk = (type: BiquadFilterType, f: number, g: number, q = 0.707) => {
      const b = ctx.createBiquadFilter();
      b.type = type;
      b.frequency.value = f;
      b.gain.value = g;
      b.Q.value = q;
      filters.push(b);
    };
    if (param(fx, "low_cut_hz") > 20)
      mk("highpass", param(fx, "low_cut_hz"), 0);
    mk("lowshelf", 120, param(fx, "low_gain_db"));
    mk("peaking", param(fx, "mid_freq_hz"), param(fx, "mid_gain_db"), 1);
    mk("highshelf", 8000, param(fx, "high_gain_db"));
    const n = 200;
    const freqs = new Float32Array(n).map(
      (_, i) => 20 * Math.pow(1000, i / (n - 1)),
    );
    const total = new Float32Array(n).fill(0);
    const mag = new Float32Array(n);
    const ph = new Float32Array(n);
    for (const f of filters) {
      f.getFrequencyResponse(freqs, mag, ph);
      for (let i = 0; i < n; i++)
        total[i] += 20 * Math.log10(Math.max(mag[i], 1e-6));
    }
    const g = c.getContext("2d");
    if (!g) return;
    const w = c.width;
    const h = c.height;
    g.clearRect(0, 0, w, h);
    g.strokeStyle = "rgba(255,255,255,0.08)";
    for (const db of [-12, -6, 0, 6, 12]) {
      const y = h / 2 - (db / 15) * (h / 2);
      g.beginPath();
      g.moveTo(0, y);
      g.lineTo(w, y);
      g.stroke();
    }
    g.strokeStyle = "#2cc9b8";
    g.lineWidth = 2;
    g.beginPath();
    for (let i = 0; i < n; i++) {
      const x = (i / (n - 1)) * w;
      const y = h / 2 - (Math.max(-15, Math.min(15, total[i])) / 15) * (h / 2);
      if (i === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    }
    g.stroke();
  }, [fx]);
  return (
    <div className="relative">
      <canvas
        ref={ref}
        width={420}
        height={110}
        className="h-[110px] w-full rounded-sm bg-surface-0/40"
        aria-label="Equalizer curve"
        role="img"
      />
      <div className="mt-0.5 flex justify-between text-caption text-n3 tabular-nums">
        {["20", "100", "500", "1k", "5k", "20k"].map((l) => (
          <span key={l}>{l}</span>
        ))}
      </div>
    </div>
  );
}

function EffectsPanel({
  track,
  edit,
  seal,
}: {
  track: Track;
  edit: Edit;
  seal: () => void;
}) {
  const set = (effects: Effect[], group: string | null = null) =>
    edit((d) => setEffects(d, track.id, effects), group);
  const eq = track.effects.find((e) => e.type === "eq");
  const [tab, setTab] = useState<"eq" | "effects">("effects");
  const [addMenu, setAddMenu] = useState<{ x: number; y: number } | null>(null);
  const uid = useId();
  // A real tab pattern below 1536 px (review S-9): ids, panels, arrow keys move between tabs.
  const tabBtn = (id: "eq" | "effects", label: string) => (
    <button
      type="button"
      role="tab"
      id={`${uid}-tab-${id}`}
      aria-controls={`${uid}-panel-${id}`}
      aria-selected={tab === id}
      tabIndex={tab === id ? 0 : -1}
      onClick={() => setTab(id)}
      onKeyDown={(e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const next = tab === "eq" ? "effects" : "eq";
        setTab(next);
        document.getElementById(`${uid}-tab-${next}`)?.focus();
      }}
      className={`h-7 rounded-md px-2.5 text-caption font-semibold ${tab === id ? "bg-n6 text-n1" : "text-n3 hover:text-n1"}`}
    >
      {label}
    </button>
  );
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2 2xl:flex-row 2xl:gap-3">
      {/* Below 1536 px the equalizer and the effects share the space as two tabs. */}
      <div role="tablist" aria-label="Track sound" className="flex gap-1 2xl:hidden">
        {tabBtn("effects", "Effects")}
        {tabBtn("eq", "Equalizer")}
      </div>
      <div role="tabpanel" id={`${uid}-panel-eq`} aria-labelledby={`${uid}-tab-eq`} className={`${tab === "eq" ? "flex" : "hidden"} min-w-0 flex-col gap-2 2xl:flex 2xl:w-[26rem] 2xl:shrink-0`}>
        <h3 className="label">
          Equalizer: {track.name}
        </h3>
        {eq ? (
          <EqCurve fx={eq} />
        ) : (
          <p className="rounded-md border border-dashed border-n5 p-3 text-caption text-n3">
            No equalizer on this track. Add one from the list.
          </p>
        )}
      </div>
      <div role="tabpanel" id={`${uid}-panel-effects`} aria-labelledby={`${uid}-tab-effects`} className={`${tab === "effects" ? "flex" : "hidden"} min-h-0 min-w-0 flex-1 flex-col gap-2 2xl:flex`}>
        <div className="flex items-center gap-2">
          <h3 className="label min-w-0 truncate">
            Effects on {track.name}
          </h3>
          {/* A menu, not a select: arrow keys on a closed select would add an effect each press. */}
          <Button
            variant="outline"
            size="xs"
            className="ml-auto shrink-0 rounded-md"
            aria-haspopup="menu"
            aria-expanded={!!addMenu}
            onClick={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              setAddMenu(addMenu ? null : { x: r.right - 240, y: r.bottom + 4 });
            }}
          >
            + Add effect
          </Button>
          {addMenu && (
            <ContextMenu
              x={addMenu.x}
              y={addMenu.y}
              label={`Add an effect to ${track.name}`}
              onClose={() => setAddMenu(null)}
              items={EFFECT_ORDER.map((t) => ({ label: EFFECTS[t].label, onSelect: () => set([...track.effects, makeEffect(t)]) }))}
            />
          )}
        </div>
        {track.effects.length === 0 && (
          <p className="flex items-center gap-1.5 text-caption text-n3">
            <Plus aria-hidden size={12} /> No effects yet. Reverb, delay,
            compressor, EQ, chorus, noise gate, de-esser and limiter are
            available; each can be switched off without losing its settings.
          </p>
        )}
        {/* Scrolls both ways inside the mixer, so a tall card (its note included) is never cut off. */}
        <div
          className="flex min-h-0 min-w-0 flex-1 items-start gap-2 overflow-auto pr-1 pb-1"
          data-testid="effects"
          data-scroll-x
        >
          {track.effects.map((fx, i) => (
            <div
              key={fx.id}
              className={`w-48 shrink-0 rounded-md border p-2 ${fx.enabled ? "border-inst/50 bg-inst/5" : "border-n6 bg-surface-1 opacity-70"}`}
            >
              <div className="mb-1 flex items-center gap-1">
                <button
                  type="button"
                  aria-pressed={fx.enabled}
                  aria-label={`${EFFECTS[fx.type].label} on/off`}
                  onClick={() =>
                    set(
                      track.effects.map((e, j) =>
                        j === i ? { ...e, enabled: !e.enabled } : e,
                      ),
                    )
                  }
                  className={`grid size-6 place-items-center rounded ${fx.enabled ? "text-inst" : "text-n3"} hover:bg-n6`}
                >
                  <Power aria-hidden size={14} weight="bold" />
                </button>
                <span className="flex-1 text-caption font-semibold">
                  {EFFECTS[fx.type].label}
                </span>
                <button
                  type="button"
                  aria-label={`Remove ${EFFECTS[fx.type].label}`}
                  onClick={() => set(track.effects.filter((_, j) => j !== i))}
                  className="grid size-6 place-items-center rounded text-n3 hover:bg-n6 hover:text-alert"
                >
                  <Trash aria-hidden size={13} />
                </button>
              </div>
              {EFFECTS[fx.type].params.map((s) => (
                <label key={s.key} className="mb-0.5 block text-caption text-n3">
                  <span className="flex justify-between">
                    {s.label}
                    <span className="text-n2 tabular-nums">
                      {param(fx, s.key).toFixed(
                        s.step < 1 ? (s.step < 0.1 ? 2 : 1) : 0,
                      )}
                      {s.unit}
                    </span>
                  </span>
                  <input
                    type="range"
                    min={s.min}
                    max={s.max}
                    step={s.step}
                    value={param(fx, s.key)}
                    onChange={(e) =>
                      set(
                        track.effects.map((x, j) =>
                          j === i
                            ? {
                                ...x,
                                params: {
                                  ...x.params,
                                  [s.key]: Number(e.currentTarget.value),
                                },
                              }
                            : x,
                        ),
                        `fx:${fx.id}:${s.key}`,
                      )
                    }
                    onPointerUp={seal}
                    className="daw-range w-full"
                  />
                </label>
              ))}
              {EFFECTS[fx.type].previewNote && (
                <p className="mt-1 text-caption text-n3">
                  {EFFECTS[fx.type].previewNote}
                </p>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function Mixer({
  doc,
  edit,
  seal,
  meterRef,
  fxTrack,
  onFxTrack,
  height = 262,
}: {
  doc: ProjectDoc;
  edit: Edit;
  seal: () => void;
  meterRef: (id: string) => (el: HTMLDivElement | null) => void;
  fxTrack: string | null;
  onFxTrack: (id: string) => void;
  height?: number;
}) {
  const track = doc.tracks.find((t) => t.id === fxTrack) ?? doc.tracks[0];
  return (
    <div
      className="flex gap-3 overflow-hidden px-3 pb-3"
      style={{ height }}
      data-testid="mixer"
    >
      <section
        aria-label="Mixer"
        className="flex min-w-0 max-w-[55%] shrink gap-1.5 overflow-x-auto"
        data-scroll-x
      >
        {doc.tracks.map((t) => (
          <Strip
            key={t.id}
            track={t}
            edit={edit}
            seal={seal}
            meterRef={meterRef(`m:${t.id}`)}
            active={t.id === track?.id}
            onFx={() => onFxTrack(t.id)}
          />
        ))}
      </section>
      <section
        aria-label="Effects"
        className="flex min-w-[20rem] flex-1 overflow-hidden rounded-md border border-n6 bg-surface-1 p-2.5"
      >
        {track ? (
          <EffectsPanel track={track} edit={edit} seal={seal} />
        ) : (
          <p className="text-caption text-n3">Add a track to use effects.</p>
        )}
      </section>
      <section
        aria-label="Master"
        className="flex w-[110px] shrink-0 flex-col items-center gap-1.5 rounded-md border border-n6 bg-surface-1 px-2 py-2"
      >
        <span className="text-caption font-semibold">Master</span>
        <div className="flex h-[6.5rem] items-stretch gap-1.5">
          <input
            type="range"
            aria-label="Master fader"
            aria-valuetext={doc.master.volume_db <= -60 ? "silent" : `${doc.master.volume_db.toFixed(1)} dB`}
            min={-40}
            max={6}
            step={0.5}
            value={Math.max(-40, doc.master.volume_db)}
            onChange={(e) => {
              const value = e.currentTarget.value;
              edit(
                (d) =>
                  setMaster(d, {
                    volume_db: Number(value) <= -40 ? -60 : Number(value),
                  }),
                "master-fader",
              );
            }}
            onPointerUp={seal}
            className="daw-range daw-fader"
          />
          <div
            aria-hidden
            className="relative w-2.5 overflow-hidden rounded-sm bg-n6"
          >
            <div
              ref={meterRef("__master")}
              data-orient="v"
              data-testid="master-meter"
              className="absolute bottom-0 w-full rounded-sm bg-gradient-to-t from-inst via-warn to-rec"
              style={{ height: 0 }}
            />
          </div>
        </div>
        <span className="text-caption text-n3 tabular-nums">
          {doc.master.volume_db <= -60 ? "-∞" : doc.master.volume_db.toFixed(1)}{" "}
          dB
        </span>
        <button
          type="button"
          aria-pressed={doc.master.limiter}
          onClick={() =>
            edit((d) => setMaster(d, { limiter: !d.master.limiter }))
          }
          className={`h-7 w-full rounded-md border px-2 text-caption font-semibold ${doc.master.limiter ? "border-inst text-inst" : "border-n5 text-n3"}`}
          title={`Keeps the peaks under ${doc.master.ceiling_db} dBFS`}
        >
          Limiter {doc.master.limiter ? "on" : "off"}
        </button>
      </section>
    </div>
  );
}
