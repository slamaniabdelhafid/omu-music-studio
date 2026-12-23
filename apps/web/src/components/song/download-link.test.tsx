import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DownloadLink, downloadUrl } from "@/components/song/download-link";

const SIGNED = "http://localhost:8000/files/ws/a/takes/take-1.flac?exp=1&sig=abc";

describe("downloadUrl", () => {
  it("adds the name as dl to a signed URL, keeping its signature", () => {
    expect(downloadUrl(SIGNED, "Luna en la Playa, take 2")).toBe(`${SIGNED}&dl=Luna%20en%20la%20Playa%2C%20take%202`);
  });

  it("starts the query when the URL has none", () => {
    expect(downloadUrl("http://x/f.flac", "a&b")).toBe("http://x/f.flac?dl=a%26b");
  });
});

describe("DownloadLink", () => {
  it("links to the attachment URL and names what it downloads", () => {
    render(<DownloadLink src={SIGNED} name="Luna en la Playa, version 1" />);
    const link = screen.getByRole("link", { name: "Download Luna en la Playa, version 1" });
    expect(link).toHaveAttribute("href", `${SIGNED}&dl=Luna%20en%20la%20Playa%2C%20version%201`);
    expect(link).toHaveAttribute("download");
  });
});
