import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { IdeasView } from "@/components/ideas/ideas-view";
import { PlayerProvider } from "@/components/player/player-provider";
import { ApiError, type Schemas } from "@/lib/api/client";

const NOTES = [
  { midi: 60, name: "C4", start_s: 0.06, duration_s: 0.48, confidence: 0.86 },
  { midi: 62, name: "D4", start_s: 0.56, duration_s: 0.46, confidence: 0.84 },
];
const idea = (over: Partial<Schemas["MelodyIdeaOut"]> = {}): Schemas["MelodyIdeaOut"] => ({
  id: "i1", song_id: "s1", status: "ready", notes: NOTES, key_hint: "C major",
  audio_url: "/files/hum", preview_url: "/files/preview", error: null, ...over,
});

function setup(
  ideas: Schemas["MelodyIdeaOut"][] | undefined,
  onUpload = vi.fn(async () => undefined),
  onDelete = vi.fn(async () => undefined),
) {
  render(
    <PlayerProvider>
      <IdeasView songId="s1" title="Neon" ideas={ideas} onUpload={onUpload} onDelete={onDelete} />
    </PlayerProvider>,
  );
  return onUpload;
}

describe("IdeasView", () => {
  it("shows the notes heard, the key hint, and both players", () => {
    setup([idea()]);
    expect(screen.getByText("2 notes · sounds like C major")).toBeInTheDocument();
    const table = within(screen.getByRole("table", { name: "Notes heard in idea 1" }));
    expect(table.getByText("C4")).toBeInTheDocument();
    expect(table.getByText("0.56 s")).toBeInTheDocument();
    expect(table.getByText("0.46 s")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play your hum, idea 1" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play plain preview of the notes, idea 1" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Neon/ })).toHaveAttribute("href", "/songs/s1");
  });

  it("says when it is still listening, when it failed, and when it heard nothing", () => {
    setup([
      idea({ id: "a", status: "pending", notes: [], preview_url: null }),
      idea({ id: "b", status: "failed", notes: [], error: "couldn't read the melody: bad file", preview_url: null }),
      idea({ id: "c", notes: [], key_hint: null, preview_url: null }),
    ]);
    expect(screen.getByRole("status")).toHaveTextContent("Listening for notes");
    expect(screen.getByRole("status")).toHaveTextContent(/first idea after OMU starts can take a minute or two/);
    expect(screen.getByRole("alert")).toHaveTextContent("bad file");
    expect(screen.getByText(/No clear notes heard/)).toBeInTheDocument();
  });

  it("is empty before the first idea", () => {
    setup([]);
    expect(screen.getByText("No ideas for this song yet.")).toBeInTheDocument();
  });

  it("uploads a picked file, and shows the reason when that fails", async () => {
    const fail = vi.fn(async () => Promise.reject(new ApiError(422, { detail: "That file is over 15 MB." })));
    setup([], fail);
    const file = new File(["x"], "hum.wav", { type: "audio/wav" });
    await userEvent.upload(screen.getByLabelText("Upload a hum"), file);
    expect(fail).toHaveBeenCalledWith(file);
    expect(await screen.findByRole("alert")).toHaveTextContent("That file is over 15 MB.");
  });

  it("deletes an idea after the confirm step, saying the recording and preview go too", async () => {
    const del = vi.fn(async () => undefined);
    setup([idea()], undefined, del);
    await userEvent.click(screen.getByRole("button", { name: "Delete idea 1" }));
    expect(screen.getByText(/Its recording and preview are removed too/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(del).toHaveBeenCalledWith("i1");
  });
});

describe("IdeasView when the ideas can't be loaded", () => {
  it("says so and offers Try again instead of an endless skeleton", async () => {
    const retry = vi.fn();
    render(
      <PlayerProvider>
        <IdeasView songId="s1" title="Neon" ideas={undefined} onUpload={vi.fn()} loadFailed onRetry={retry} />
      </PlayerProvider>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t load the ideas");
    expect(screen.queryByLabelText("Loading ideas")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledOnce();
  });
});
