import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider } from "@/components/player/player-provider";
import { StudioView, type StudioViewProps } from "@/components/studio/studio-view";
import type { WaveformProps } from "@/components/studio/waveform";
import type { Schemas } from "@/lib/api/client";

// wavesurfer.js draws on a canvas, which jsdom doesn't have: the lane is replaced by a stub that
// records what it was given and hands the transport spy controls.
const controls = { playPause: vi.fn(), stop: vi.fn(), seek: vi.fn() };
const lane: { last: WaveformProps | null } = { last: null };
vi.mock("@/components/studio/lazy-waveform", () => ({
  LazyWaveform: (props: WaveformProps) => {
    lane.last = props;
    props.onReady(controls);
    return <div data-testid="waveform" aria-label={props.label} />;
  },
}));

const NOW = "2026-10-21T10:00:00Z";
const song: Schemas["SongOut"] = {
  id: "s1", title: "Neon on the Wet Road", status: "ready", project_id: null, current_version_id: "v1", updated_at: NOW,
  version_count: 1, current_version_number: 1, duration_s: 80, master_url: "/files/master.mp3", latest_run: null, latest_generation_id: null,
  versions: [{ id: "v1", version_number: 1, generation_id: "g1", selected_candidate_id: null, kind: "create", entry_stage: "direction", mix_url: null, master_url: "/files/master.mp3", duration_s: 80, created_at: NOW }],
  messages: [],
};
const version: Schemas["VersionDetailOut"] = {
  id: "v1", version_number: 1, kind: "create", entry_stage: "direction", created_at: NOW, takes: [], selected_index: null,
  selection_reason: null, ranking: [], brief: null, mix: null, master: null,
  plan: {
    bpm: 104, key: "F minor", time_signature: "4/4", notes: "",
    sections: [
      { name: "Verse", kind: "verse", duration_s: 40, energy: 0.4 },
      { name: "Chorus", kind: "chorus", duration_s: 40, energy: 0.9 },
    ],
  },
};
const reverb = { op: "add_effect", track: "mix", effect: "reverb", mix: 0.3, range: { start_s: 40, end_s: 56 } };
const edits: Schemas["EditsOut"] = {
  version_id: "v1", version_number: 1, carries_over_to_new_versions: false, scope_note: "These edits belong to version 1. A new version starts with no edits; these stay on this one.", schema_version: 1, batches: [{ id: "b1", message_id: null, ops: [reverb], undone: false }],
  effective: { mix: { gain_db: 2, pan: -0.25, muted: false, soloed: false, pitch_semitones: 0, stretch_ratio: 1, chain: [reverb], automation: [], sample: {} } },
  can_undo: true, can_redo: false,
};

function setup(over: Partial<StudioViewProps> = {}) {
  const props: StudioViewProps = {
    song, version, edits, busy: false, exchanges: [], confirmBlockedBecause: null, stepPending: false,
    onSend: vi.fn(), onConfirm: vi.fn(), onUndo: vi.fn(), onRedo: vi.fn(),
    snapshots: { snapshots: [], onTake: vi.fn(), onRestore: vi.fn() },
    ...over,
  };
  render(
    <PlayerProvider>
      <StudioView {...props} />
    </PlayerProvider>,
  );
  return props;
}

beforeEach(() => {
  vi.clearAllMocks();
  lane.last = null;
});

describe("StudioView", () => {
  it("lays out the plan's sections, the Mix lane and where its edits leave it", () => {
    setup();
    const sections = within(screen.getByRole("list", { name: "Sections" }));
    expect(sections.getByText("Verse")).toBeInTheDocument();
    expect(sections.getByText("Chorus")).toBeInTheDocument();
    const tracks = within(screen.getByRole("list", { name: "Tracks" }));
    expect(tracks.getByText("Mix")).toBeInTheDocument();
    expect(tracks.getByText("+2.0 dB")).toBeInTheDocument();
    expect(tracks.getByText("25L")).toBeInTheDocument();
    expect(tracks.getByText("1")).toBeInTheDocument();
  });

  it("feeds the waveform the version's audio, placeholder peaks and the ranged edit as a region", () => {
    setup();
    expect(lane.last?.url).toBe("/files/master.mp3");
    expect(lane.last?.duration).toBe(80);
    expect(lane.last?.peaks.length).toBeGreaterThan(100);
    expect(lane.last?.regions).toEqual([{ id: "b1-0", track: "mix", start: 40, end: 56, label: "Reverb 30 % wet" }]);
  });

  it("says the edit list belongs to this version only (D-083)", () => {
    setup();
    expect(screen.getByText(/These edits belong to version 1\. A new version starts with no edits/)).toBeInTheDocument();
  });

  it("writes the time readout from the audio clock, without React state", () => {
    setup();
    lane.last?.onTime(75.4);
    expect(screen.getByLabelText("Position")).toHaveTextContent("1:15");
  });

  it("plays with the button and with Space, but not while typing", () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    fireEvent.keyDown(window, { key: " " });
    expect(controls.playPause).toHaveBeenCalledTimes(2);
    fireEvent.keyDown(screen.getByLabelText("Ask for a change"), { key: " " });
    expect(controls.playPause).toHaveBeenCalledTimes(2);
  });

  it("undoes with Ctrl+Z only when there is something to undo, and never inside the chat box", () => {
    const p = setup();
    fireEvent.keyDown(window, { key: "z", ctrlKey: true });
    expect(p.onUndo).toHaveBeenCalledOnce();
    fireEvent.keyDown(screen.getByLabelText("Ask for a change"), { key: "z", ctrlKey: true });
    expect(p.onUndo).toHaveBeenCalledOnce();
    fireEvent.keyDown(window, { key: "z", ctrlKey: true, shiftKey: true });
    expect(p.onRedo).not.toHaveBeenCalled();
  });

  it("blocks new audio while a version is being made", () => {
    setup({
      busy: true,
      exchanges: [
        {
          text: "new drums",
          result: {
            kind: "creative_edit", reply: "New drums need new audio.", applied: [], clamped: [], rejected: [], question: null,
            regeneration: { entry_stage: "generation", rationale: "", needs_gpu: true, edits_carry_over: false, edits_left_behind: 0 },
            user_message_id: "u1", reply_message_id: "r1", edits,
          },
        },
      ],
    });
    expect(screen.getByText("A version is being made right now.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make version 2" })).toBeDisabled();
  });

  it("explains an empty timeline when the song has no finished version", () => {
    setup({ song: { ...song, current_version_id: null, versions: [] }, version: undefined, edits: undefined });
    expect(screen.getByText(/no finished version yet/)).toBeInTheDocument();
    expect(screen.queryByTestId("waveform")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play" })).toBeDisabled();
  });

  // D-186: narrow windows get the stacked page (no more "needs a wider window" notice); the way
  // back to the song is the bar's back link, at every width.
  it("names the page and offers the way back to the song", () => {
    setup();
    expect(screen.getByRole("heading", { name: "Chat edits: Neon on the Wet Road" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Neon on the Wet Road" })).toHaveAttribute("href", "/songs/s1");
  });

  it("plays a chosen voice take with the mix, shifted by its offset, at its volume (D-099)", async () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    const takes: Schemas["VoiceTakeOut"][] = [
      { id: "t1", song_id: "s1", version_id: "v1", status: "ready", audio_url: "/files/take", error: null, check: { offset_ms: 120, notes: ["Starts 120 ms late."] } },
    ];
    setup({ voice: { takes, onUpload: vi.fn(), onDelete: vi.fn() } });
    expect(screen.queryByTestId("take-audio")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Play with the mix" }));
    const audio = screen.getByTestId("take-audio") as HTMLAudioElement;
    expect(audio.getAttribute("src")).toBe("/files/take");
    expect(audio.volume).toBeCloseTo(0.8);
    fireEvent.change(screen.getByLabelText("Take volume"), { target: { value: "0.5" } });
    expect(audio.volume).toBeCloseTo(0.5);

    act(() => lane.last!.onTime(10));
    expect(audio.currentTime).toBeCloseTo(10.12);
    act(() => lane.last!.onPlayingChange(true));
    expect(play).toHaveBeenCalled();
    act(() => lane.last!.onPlayingChange(false));
    expect(pause).toHaveBeenCalled();
    play.mockRestore();
    pause.mockRestore();
  });
});
