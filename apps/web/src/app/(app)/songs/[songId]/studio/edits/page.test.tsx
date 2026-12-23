import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { StudioViewProps } from "@/components/studio/studio-view";
import { ApiError } from "@/lib/api/client";
import StudioPage from "./page";

// The route's job is wiring: the right song, the hooks, and what each callback calls.
vi.mock("next/navigation", () => ({ useParams: () => ({ songId: "s1" }) }));

const view: { props: StudioViewProps | null } = { props: null };
vi.mock("@/components/studio/studio-view", () => ({
  StudioView: (props: StudioViewProps) => {
    view.props = props;
    return <p>studio for {props.song.title}</p>;
  },
}));

const chatResult = { kind: "mix_edit", reply: "Done.", reply_message_id: "r1" };
const h = {
  song: { data: undefined as unknown, isError: false, error: null as unknown, refetch: vi.fn() },
  chat: { mutateAsync: vi.fn(async () => chatResult), isPending: false },
  step: { mutate: vi.fn(), isPending: false },
  revise: { mutateAsync: vi.fn(async () => ({})) },
  gpu: { data: { status: "stopped" } },
  take: { mutateAsync: vi.fn(async () => ({})) },
  restore: { mutateAsync: vi.fn(async () => ({})) },
  addTake: { mutateAsync: vi.fn(async () => ({})) },
  deleteTake: { mutateAsync: vi.fn(async () => undefined) },
  upload: vi.fn(async () => ({ id: "asset-1" })),
  edits: vi.fn<(...args: unknown[]) => { data: undefined }>(() => ({ data: undefined })),
  version: vi.fn<(...args: unknown[]) => { data: undefined }>(() => ({ data: undefined })),
};
vi.mock("@/lib/api/hooks", () => ({
  useSong: () => h.song,
  useGeneration: () => ({ data: undefined }),
  useVersion: (...a: unknown[]) => h.version(...a),
  useEdits: (...a: unknown[]) => h.edits(...a),
  useChatEdit: () => h.chat,
  useEditStep: () => h.step,
  useRevise: () => h.revise,
  useGpu: () => h.gpu,
  useSnapshots: () => ({ data: [{ id: "x1", name: "first", ops: 1 }] }),
  useTakeSnapshot: () => h.take,
  useRestoreSnapshot: () => h.restore,
  useVoiceTakes: () => ({ data: [] }),
  useAddVoiceTake: () => h.addTake,
  useDeleteVoiceTake: () => h.deleteTake,
}));
vi.mock("@/lib/api/uploads", () => ({ useUploadAudio: () => h.upload }));

const SONG = { id: "s1", title: "Neon on the Wet Road", status: "ready", current_version_id: "v1", versions: [], messages: [] };

beforeEach(() => {
  vi.clearAllMocks();
  view.props = null;
  h.song = { data: SONG, isError: false, error: null, refetch: vi.fn() };
});

describe("/songs/[songId]/studio", () => {
  it("renders the Studio for the song in the URL, on its current version", () => {
    render(<StudioPage />);
    expect(screen.getByText("studio for Neon on the Wet Road")).toBeInTheDocument();
    expect(h.version).toHaveBeenCalledWith("s1", "v1");
    expect(h.edits).toHaveBeenCalledWith("s1", true);
  });

  it("sends chat to the edit engine and keeps each answer for the dock", async () => {
    const { rerender } = render(<StudioPage />);
    await view.props!.onSend("more reverb");
    rerender(<StudioPage />);
    expect(h.chat.mutateAsync).toHaveBeenCalledWith("more reverb");
    expect(view.props!.exchanges).toEqual([{ text: "more reverb", result: chatResult }]);
  });

  it("confirms new audio through the regeneration route with the quoted entry stage", async () => {
    render(<StudioPage />);
    await view.props!.onConfirm("new drums", { entry_stage: "generation", rationale: "", needs_gpu: true, edits_carry_over: false, edits_left_behind: 0 });
    expect(h.revise.mutateAsync).toHaveBeenCalledWith({ instruction: "new drums", entry_stage: "generation" });
  });

  it("undoes and redoes through the edit routes, and passes on why the GPU blocks new audio", () => {
    render(<StudioPage />);
    view.props!.onUndo();
    view.props!.onRedo();
    expect(h.step.mutate).toHaveBeenNthCalledWith(1, true);
    expect(h.step.mutate).toHaveBeenNthCalledWith(2, false);
    expect(view.props!.confirmBlockedBecause).toMatch(/GPU is stopped/);
  });

  it("says plainly when the song isn't yours or doesn't exist", () => {
    h.song = { data: undefined, isError: true, error: new ApiError(404, { detail: "song not found" }), refetch: vi.fn() };
    render(<StudioPage />);
    expect(screen.getByRole("heading", { name: "This song isn’t in your library" })).toBeInTheDocument();
    expect(view.props).toBeNull();
  });

  it("takes and restores snapshots through the snapshot routes", async () => {
    render(<StudioPage />);
    expect(view.props!.snapshots.snapshots).toEqual([{ id: "x1", name: "first", ops: 1 }]);
    await view.props!.snapshots.onTake("before drums");
    await view.props!.snapshots.onRestore("x1");
    expect(h.take.mutateAsync).toHaveBeenCalledWith("before drums");
    expect(h.restore.mutateAsync).toHaveBeenCalledWith("x1");
  });

  it("uploads a voice take as a voice_take and links it to the current version", async () => {
    render(<StudioPage />);
    const file = new File(["x"], "take.wav", { type: "audio/wav" });
    await view.props!.voice!.onUpload(file);
    expect(h.upload).toHaveBeenCalledWith(file, "voice_take");
    expect(h.addTake.mutateAsync).toHaveBeenCalledWith("asset-1");
  });

  it("deletes a voice take through the delete route", async () => {
    render(<StudioPage />);
    await view.props!.voice!.onDelete!("t9");
    expect(h.deleteTake.mutateAsync).toHaveBeenCalledWith("t9");
  });
});
