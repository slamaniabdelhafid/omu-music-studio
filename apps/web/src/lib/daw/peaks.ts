/**
 * Waveform peaks from decoded audio (D-118): the real samples, not placeholders. One pass per file
 * keeps the largest absolute value of each block of BLOCK samples (all channels); drawing then
 * picks the maximum over the blocks under each pixel, so any zoom level stays cheap.
 */

export const BLOCK = 256;

export type Peaks = { data: Float32Array; rate: number; block: number };

export function computePeaks(channels: Float32Array[], rate: number, block = BLOCK): Peaks {
  const n = channels[0]?.length ?? 0;
  const out = new Float32Array(Math.ceil(n / block));
  for (const ch of channels) {
    for (let b = 0; b < out.length; b++) {
      let m = out[b];
      const end = Math.min((b + 1) * block, n);
      for (let i = b * block; i < end; i++) {
        const v = ch[i] < 0 ? -ch[i] : ch[i];
        if (v > m) m = v;
      }
      out[b] = m;
    }
  }
  return { data: out, rate, block };
}

export function peaksOf(buf: AudioBuffer): Peaks {
  const chans = Array.from({ length: buf.numberOfChannels }, (_, i) => buf.getChannelData(i));
  return computePeaks(chans, buf.sampleRate);
}

/** The peak for each of `width` columns covering source seconds [from, to). */
export function columns(p: Peaks, from: number, to: number, width: number): Float32Array {
  const out = new Float32Array(Math.max(0, Math.floor(width)));
  if (!out.length || to <= from) return out;
  const perBlock = p.block / p.rate; // seconds per block
  for (let x = 0; x < out.length; x++) {
    const a = Math.floor((from + ((to - from) * x) / out.length) / perBlock);
    const b = Math.max(a + 1, Math.floor((from + ((to - from) * (x + 1)) / out.length) / perBlock));
    let m = 0;
    for (let i = Math.max(0, a); i < Math.min(b, p.data.length); i++) if (p.data[i] > m) m = p.data[i];
    out[x] = m;
  }
  return out;
}
