import { describe, expect, it } from "vitest";
import { cn } from "cn";

describe("cn knows the type scale", () => {
  it("keeps a colour next to a scale size (a white label vanished on a white button)", () => {
    expect(cn("bg-white text-black", "text-small")).toContain("text-black");
    expect(cn("text-ui", "text-caption")).toBe("text-caption");
  });
});
