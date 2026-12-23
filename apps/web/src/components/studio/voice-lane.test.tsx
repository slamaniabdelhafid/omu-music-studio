import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { PlayerProvider } from "@/components/player/player-provider";
import { VoiceLane } from "@/components/studio/voice-lane";
import type { Schemas } from "@/lib/api/client";

const take = (over: Partial<Schemas["VoiceTakeOut"]> = {}): Schemas["VoiceTakeOut"] => ({
  id: "t1", song_id: "s1", version_id: "v2", status: "ready", audio_url: "/files/take", error: null,
  check: { offset_ms: 120, confidence: 0.82, notes: ["Starts 120 ms late.", "Very quiet (-40 dBFS): record closer or turn the input up."] },
  ...over,
});

function setup(takes: Schemas["VoiceTakeOut"][] | undefined, onUpload = vi.fn(async () => undefined)) {
  render(
    <PlayerProvider>
      <VoiceLane versionNumber={2} takes={takes} onUpload={onUpload} />
    </PlayerProvider>,
  );
  return onUpload;
}

describe("VoiceLane", () => {
  it("names the version the takes belong to and shows each take's check", () => {
    setup([take()]);
    expect(screen.getByRole("heading", { name: /My vocal · takes on version 2/ })).toBeInTheDocument();
    const check = within(screen.getByRole("list", { name: "Check of take 1" }));
    expect(check.getByText("Starts 120 ms late.")).toBeInTheDocument();
    expect(check.getByText(/Very quiet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play voice take 1" })).toBeInTheDocument();
  });

  it("shows a running check and a failed one", () => {
    setup([take({ id: "a", status: "pending", check: {} }), take({ id: "b", status: "failed", check: {}, error: "couldn't check the take: no master" })]);
    expect(screen.getByRole("status")).toHaveTextContent("Checking against the guide");
    expect(screen.getByRole("alert")).toHaveTextContent("no master");
  });

  it("explains what to do before the first take, and uploads one", async () => {
    const up = setup([]);
    expect(screen.getByText(/Record yourself singing over this version/)).toBeInTheDocument();
    const file = new File(["x"], "take.wav", { type: "audio/wav" });
    await userEvent.upload(screen.getByLabelText("Add a take"), file);
    expect(up).toHaveBeenCalledWith(file);
  });

  it("deletes a take after the confirm step", async () => {
    const del = vi.fn(async () => undefined);
    render(
      <PlayerProvider>
        <VoiceLane versionNumber={2} takes={[take()]} onUpload={vi.fn()} onDelete={del} />
      </PlayerProvider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Delete take 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(del).toHaveBeenCalledWith("t1");
  });

  it("chooses the take that plays with the mix, and sets its volume", async () => {
    const onSelect = vi.fn();
    const onVolume = vi.fn();
    const { rerender } = render(
      <PlayerProvider>
        <VoiceLane versionNumber={2} takes={[take()]} onUpload={vi.fn()} playWith={{ selectedId: null, onSelect, volume: 0.8, onVolume }} />
      </PlayerProvider>,
    );
    const toggle = screen.getByRole("button", { name: "Play with the mix" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByLabelText("Take volume")).not.toBeInTheDocument();
    await userEvent.click(toggle);
    expect(onSelect).toHaveBeenCalledWith("t1");
    rerender(
      <PlayerProvider>
        <VoiceLane versionNumber={2} takes={[take()]} onUpload={vi.fn()} playWith={{ selectedId: "t1", onSelect, volume: 0.8, onVolume }} />
      </PlayerProvider>,
    );
    expect(screen.getByRole("button", { name: "Plays with the mix" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.change(screen.getByLabelText("Take volume"), { target: { value: "0.4" } });
    expect(onVolume).toHaveBeenCalledWith(0.4);
    await userEvent.click(screen.getByRole("button", { name: "Plays with the mix" }));
    expect(onSelect).toHaveBeenLastCalledWith(null);
  });
});
