/**
 * WAV encoding in the browser (D-118): the recorder captures raw samples, and the server reads WAV
 * with libsndfile (it can't read MediaRecorder's WebM/Opus without ffmpeg). 24-bit PCM keeps the
 * take's quality; 16-bit is available for tests and small files.
 */

export function encodeWav(channels: Float32Array[], rate: number, bits: 16 | 24 = 24): Blob {
  const frames = channels[0]?.length ?? 0;
  const nch = channels.length;
  const bytes = bits / 8;
  const dataSize = frames * nch * bytes;
  const buf = new ArrayBuffer(44 + dataSize);
  const v = new DataView(buf);
  const text = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  text(0, "RIFF");
  v.setUint32(4, 36 + dataSize, true);
  text(8, "WAVE");
  text(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); // PCM
  v.setUint16(22, nch, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * nch * bytes, true);
  v.setUint16(32, nch * bytes, true);
  v.setUint16(34, bits, true);
  text(36, "data");
  v.setUint32(40, dataSize, true);
  // Plain byte writes into one typed array: several times faster than DataView calls, so a long
  // take encodes in a fraction of a second (measured in model.test.ts at 10 minutes of 48 kHz).
  const out = new Uint8Array(buf);
  const max = bits === 16 ? 32767 : 8388607;
  let o = 44;
  for (let i = 0; i < frames; i++) {
    for (let c = 0; c < nch; c++) {
      let s = channels[c][i];
      s = s > 1 ? 1 : s < -1 ? -1 : s;
      const q = Math.round(s * max);
      out[o] = q & 0xff;
      out[o + 1] = (q >> 8) & 0xff;
      if (bits === 24) out[o + 2] = (q >> 16) & 0xff;
      o += bytes;
    }
  }
  return new Blob([buf], { type: "audio/wav" });
}
