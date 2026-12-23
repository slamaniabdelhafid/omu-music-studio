/* OMU Studio recorder (D-118): captures the microphone's raw samples, starting at an exact
   AudioContext time, and posts them to the page in blocks. Sample-accurate start: the first frame
   kept is the first one at or after `at`, so a take lines up with the playback it was sung over. */
class RecorderProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.at = Infinity;
    this.stopAt = Infinity;
    this.blocks = [];
    this.size = 0;
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.cmd === "start") {
        this.at = m.at;
        this.stopAt = Infinity;
        this.session = m.session; // echoed on every block and the end (D-179)
        this.blocks = [];
        this.size = 0;
      } else if (m.cmd === "stop") {
        this.stopAt = m.at ?? currentTime;
      } else if (m.cmd === "cancel") {
        this.at = Infinity;
        this.blocks = [];
        this.size = 0;
      }
    };
  }

  flush(final) {
    if (this.size) {
      const out = new Float32Array(this.size);
      let o = 0;
      for (const b of this.blocks) {
        out.set(b, o);
        o += b.length;
      }
      this.port.postMessage({ type: "data", samples: out, session: this.session }, [out.buffer]);
      this.blocks = [];
      this.size = 0;
    }
    if (final) this.port.postMessage({ type: "done", frame: currentFrame, session: this.session });
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch && this.at !== Infinity) {
      const n = ch.length;
      const t0 = currentTime;
      const t1 = currentTime + n / sampleRate;
      if (t1 > this.at && t0 < this.stopAt) {
        const from = Math.max(0, Math.round((this.at - t0) * sampleRate));
        const to = Math.min(n, Math.round((this.stopAt - t0) * sampleRate));
        if (to > from) {
          this.blocks.push(ch.slice(from, to));
          this.size += to - from;
        }
        if (this.size >= sampleRate / 4) this.flush(false); // every ~250 ms: the page stays light
      }
      if (t1 >= this.stopAt) {
        this.at = Infinity;
        this.stopAt = Infinity;
        this.flush(true);
      }
    }
    return true;
  }
}
registerProcessor("omu-recorder", RecorderProcessor);
