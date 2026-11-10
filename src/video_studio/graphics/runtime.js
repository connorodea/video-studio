// Injected into every scene before any page script runs (see render.py). Makes time, randomness and timers a pure
// function of the frame index, so the same scene renders the same pixels every run.
(() => {
  const EPOCH_MS = 1767225600000; // 2026-01-01T00:00:00Z: fixed so Date output is reproducible
  let virtualMs = 0;
  let nextId = 1;
  let rafQueue = [];

  Object.defineProperty(performance, "now", { value: () => virtualMs, configurable: true, writable: true });

  const RealDate = Date;
  class VirtualDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) {
        super(EPOCH_MS + virtualMs);
      } else {
        super(...args);
      }
    }
    static now() {
      return EPOCH_MS + virtualMs;
    }
  }
  Object.defineProperty(window, "Date", { value: VirtualDate, writable: true, configurable: true });

  // mulberry32 with a fixed seed: Math.random is reproducible across runs.
  let seed = 1;
  Math.random = function () {
    seed |= 0;
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };

  // Frame callbacks run only when the renderer seeks, never on a wall-clock tick.
  window.requestAnimationFrame = (cb) => {
    const id = nextId++;
    rafQueue.push([id, cb]);
    return id;
  };
  window.cancelAnimationFrame = (id) => {
    rafQueue = rafQueue.filter(([queued]) => queued !== id);
  };
  // Timers never fire on their own. Scenes draw from __vsSeek(t) instead.
  window.setTimeout = () => nextId++;
  window.setInterval = () => nextId++;
  window.clearTimeout = () => {};
  window.clearInterval = () => {};

  // Called by capture.mjs once per frame with t in seconds.
  window.__vsSeekFrame = (tSeconds) => {
    virtualMs = tSeconds * 1000;
    const queued = rafQueue;
    rafQueue = [];
    for (const [, cb] of queued) {
      cb(virtualMs);
    }
    if (typeof window.__vsSeek === "function") {
      window.__vsSeek(tSeconds);
    }
  };

  window.__vsParams = __VS_PARAMS__;
})();
