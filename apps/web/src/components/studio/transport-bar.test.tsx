import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { TransportBar, type TransportBarProps } from "@/components/studio/transport-bar";

function setup(over: Partial<TransportBarProps> = {}) {
  const props: TransportBarProps = {
    title: "Neon on the Wet Road",
    backHref: "/songs/s1",
    playing: false,
    canPlay: true,
    onPlayPause: vi.fn(),
    onStop: vi.fn(),
    timeRef: { current: null },
    duration: 196,
    bpm: 104,
    musicalKey: "F minor",
    timeSignature: "4/4",
    canUndo: true,
    canRedo: false,
    pending: false,
    onUndo: vi.fn(),
    onRedo: vi.fn(),
    ...over,
  };
  render(<TransportBar {...props} />);
  return props;
}

describe("TransportBar", () => {
  it("shows the song, the plan's tempo, metre and key, and the length", () => {
    setup();
    expect(screen.getByRole("link", { name: /Neon on the Wet Road/ })).toHaveAttribute("href", "/songs/s1");
    expect(screen.getByText("104 BPM")).toBeInTheDocument();
    expect(screen.getByText("4/4")).toBeInTheDocument();
    expect(screen.getByText("F minor")).toBeInTheDocument();
    expect(screen.getByText("/ 3:16")).toBeInTheDocument();
  });

  it("plays, stops, and undoes; redo waits until something was undone", async () => {
    const p = setup();
    await userEvent.click(screen.getByRole("button", { name: "Play" }));
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    await userEvent.click(screen.getByRole("button", { name: /Undo/ }));
    expect(p.onPlayPause).toHaveBeenCalledOnce();
    expect(p.onStop).toHaveBeenCalledOnce();
    expect(p.onUndo).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: /Redo/ })).toBeDisabled();
  });

  it("names the pause action while playing", () => {
    setup({ playing: true });
    expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();
  });

  it("disables play without audio and undo/redo while a request is in flight", () => {
    setup({ canPlay: false, pending: true, canRedo: true });
    expect(screen.getByRole("button", { name: "Play" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Stop" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Undo/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Redo/ })).toBeDisabled();
  });
});
