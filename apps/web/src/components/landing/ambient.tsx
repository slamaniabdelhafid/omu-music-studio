/**
 * The landing's background (D-196): warm graphite glows that drift slowly, with a still film
 * grain on top. CSS only (globals.css, "Landing"): no video, no third-party request, no library.
 * The glows stay dark enough that cream text keeps at least 4.5:1 in every frame (measured);
 * with reduced motion they hold still.
 */
export function Ambient({ fixed = true }: { fixed?: boolean }) {
  return <div aria-hidden className={`landing-ambient ${fixed ? "fixed" : "absolute"} inset-0`} />;
}
