/**
 * A music-like fixture for the audio tests (D-132), the same recipe as the bench song
 * (apps/api/scripts/bench/make_song.py): kick, snare, hats, a distorted bass, chords and a lead,
 * stereo, soft-clipped and normalized to -1 dBFS, written as a 24-bit WAV. Dense, loud and
 * full-band like a finished song, which is what summing, clipping and decoding checks need.
 */

function rng(seed: number) {
  let s = seed;
  return () => ((s = (s * 16807) % 2147483647) / 2147483647) * 2 - 1;
}

export function musicSamples(seconds: number, rate = 48000, bpm = 96): [Float32Array, Float32Array] {
  const n = Math.floor(seconds * rate);
  const L = new Float32Array(n);
  const R = new Float32Array(n);
  const rand = rng(7);
  const beat = 60 / bpm;
  const place = (sig: Float32Array, at: number, pan = 0) => {
    const i0 = Math.floor(at * rate);
    for (let i = 0; i < sig.length && i0 + i < n; i++) {
      L[i0 + i] += sig[i] * (1 - Math.max(0, pan));
      R[i0 + i] += sig[i] * (1 + Math.min(0, pan));
    }
  };
  const make = (secs: number, f: (t: number) => number) => {
    const out = new Float32Array(Math.floor(secs * rate));
    for (let i = 0; i < out.length; i++) out[i] = f(i / rate);
    return out;
  };
  const kick = make(0.35, (t) => Math.sin(2 * Math.PI * (50 + 90 * Math.exp(-t * 25)) * t) * Math.exp(-t * 9));
  const snare = make(0.2, (t) => rand() * Math.exp(-t * 22) * 0.5 + Math.sin(2 * Math.PI * 190 * t) * Math.exp(-t * 30) * 0.4);
  const hat = make(0.05, (t) => rand() * Math.exp(-t * 90) * 0.12);
  const roots = [45, 41, 48, 43];
  const hz = (m: number) => 440 * Math.pow(2, (m - 69) / 12);
  for (let bar = 0; bar * 4 * beat < seconds; bar++) {
    const b0 = bar * 4 * beat;
    const root = roots[bar % 4];
    for (let q = 0; q < 4; q++) {
      place(kick, b0 + q * beat, 0);
      if (q % 2 === 1) place(snare, b0 + q * beat, 0.1);
      place(hat, b0 + q * beat, -0.4);
      place(hat, b0 + q * beat + beat / 2, -0.4);
    }
    const bass = make(beat / 2, (t) => Math.tanh(2.5 * Math.sin(2 * Math.PI * hz(root) * t)) * Math.exp(-t * 3) * 0.35);
    for (let e = 0; e < 8; e++) place(bass, b0 + (e * beat) / 2);
    const third = bar % 4 === 0 ? 3 : 4;
    const len = 4 * beat;
    const chord = make(len, (t) => [0, third, 7].reduce((a, iv) => a + Math.sin(2 * Math.PI * hz(root + 12 + iv) * t + iv), 0) * Math.min(1, t / 0.3, (len - t) / 0.3) * 0.08);
    place(chord, b0, 0.3);
    place(chord, b0 + 0.012, -0.3);
    if (Math.floor(bar / 4) % 2 === 1)
      for (let e = 0; e < 8; e++) {
        const m = 69 + [0, 3, 5, 7, 10, 12][Math.floor(((rand() + 1) / 2) * 5.999)];
        place(make(beat / 2, (t) => Math.sin(2 * Math.PI * hz(m) * t) * Math.exp(-t * 4) * 0.15), b0 + (e * beat) / 2, -0.15);
      }
  }
  let peak = 0;
  for (const ch of [L, R]) for (let i = 0; i < n; i++) peak = Math.max(peak, Math.abs((ch[i] = Math.tanh(ch[i] * 1.6))));
  const g = Math.pow(10, -1 / 20) / peak;
  for (const ch of [L, R]) for (let i = 0; i < n; i++) ch[i] *= g;
  return [L, R];
}

/** A 24-bit stereo WAV of the fixture, scaled by `gain`. */
export function musicWav(seconds: number, rate = 48000, gain = 1): Buffer {
  const [L, R] = musicSamples(seconds, rate);
  const frames = L.length;
  const buf = Buffer.alloc(44 + frames * 6);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + frames * 6, 4);
  buf.write("WAVE", 8);
  buf.write("fmt ", 12);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(2, 22);
  buf.writeUInt32LE(rate, 24);
  buf.writeUInt32LE(rate * 6, 28);
  buf.writeUInt16LE(6, 32);
  buf.writeUInt16LE(24, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(frames * 6, 40);
  for (let i = 0; i < frames; i++)
    for (let c = 0; c < 2; c++) {
      const v = Math.max(-8388608, Math.min(8388607, Math.round((c ? R : L)[i] * gain * 8388607)));
      buf.writeIntLE(v, 44 + i * 6 + c * 3, 3);
    }
  return buf;
}
