/**
 * Consented audio capture for live sessions.
 *
 * Capture starts only from an explicit action in a session whose consent is recorded on the server, is
 * always shown by the capture indicator, and stops at once on pause or stop. Audio is held in memory for
 * the utterance being spoken, sent to the API as 16 kHz mono 16-bit WAV, and dropped. Nothing is written
 * to disk or to browser storage, and nothing is captured through any hidden path: the microphone and the
 * shared-tab prompt are the browser's own, visible permission prompts.
 */

export const TARGET_RATE = 16_000;
/** the API accepts at most 60 s per request; an utterance is closed well before that */
export const MAX_UTTERANCE_S = 45;

/** Linear-interpolation resampling to the target rate (mono). */
export function downsample(input: Float32Array, fromRate: number, toRate: number = TARGET_RATE): Float32Array {
  if (fromRate === toRate || input.length === 0) return input.slice();
  if (fromRate < toRate) throw new Error("the capture rate is lower than 16 kHz");
  const ratio = fromRate / toRate;
  const length = Math.floor(input.length / ratio);
  const out = new Float32Array(length);
  for (let i = 0; i < length; i++) {
    // average the source samples that fall into this output sample: a cheap low-pass before decimation
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j];
    out[i] = end > start ? sum / (end - start) : input[start] ?? 0;
  }
  return out;
}

/** 16-bit PCM WAV container around mono samples in the range -1..1. */
export function encodeWav(samples: Float32Array, sampleRate: number = TARGET_RATE): ArrayBuffer {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const ascii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };
  ascii(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  ascii(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buffer;
}

export function concat(chunks: Float32Array[]): Float32Array {
  const out = new Float32Array(chunks.reduce((n, c) => n + c.length, 0));
  let offset = 0;
  for (const c of chunks) {
    out.set(c, offset);
    offset += c.length;
  }
  return out;
}

/** Root-mean-square level of a block, 0..1. Used only for the input meter. */
export function level(samples: Float32Array): number {
  if (samples.length === 0) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / samples.length);
}

export type Microphone = { deviceId: string; label: string };

/** Input devices. Labels are empty until the browser's microphone permission was granted once. */
export async function listMicrophones(): Promise<Microphone[]> {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const devices = await navigator.mediaDevices.enumerateDevices();
  return devices.filter((d) => d.kind === "audioinput").map((d, i) => ({ deviceId: d.deviceId, label: d.label || `Microphone ${i + 1}` }));
}

export type CaptureSource = "microphone" | "meeting_audio";

export type Capture = {
  /** samples of the utterance so far, at 16 kHz */
  take(): Float32Array;
  /** forget the utterance so far (after the server closed it) */
  reset(): void;
  seconds(): number;
  stop(): void;
  readonly source: CaptureSource;
  readonly startedAt: number;
};

/**
 * Starts capturing. `microphone` uses the chosen input device. `meeting_audio` asks the browser to share a
 * tab or screen with its audio: the browser shows its own picker and its own sharing indicator.
 */
export async function startCapture(source: CaptureSource, deviceId: string | null, onLevel: (rms: number) => void, onEnded: () => void): Promise<Capture> {
  if (!navigator.mediaDevices) throw new Error("This browser cannot capture audio here. Type or paste the question instead.");
  let stream: MediaStream;
  if (source === "meeting_audio") {
    if (!navigator.mediaDevices.getDisplayMedia) throw new Error("This browser cannot share meeting audio. Use the microphone, or paste captions.");
    stream = await navigator.mediaDevices.getDisplayMedia({ audio: true, video: true });
    if (stream.getAudioTracks().length === 0) {
      stream.getTracks().forEach((t) => t.stop());
      throw new Error("No audio was shared. Choose a tab or screen and switch on its audio in the browser's prompt.");
    }
    stream.getVideoTracks().forEach((t) => t.stop()); // only the audio is used; the picture is never read
  } else {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: deviceId ? { exact: deviceId } : undefined, channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  }
  const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
  const context = new Ctx();
  const node = context.createMediaStreamSource(stream);
  // ScriptProcessor is used on purpose: it needs no separately loaded worklet module, so the page's strict
  // content-security policy stays unchanged.
  const processor = context.createScriptProcessor(4096, 1, 1);
  const silent = context.createGain();
  silent.gain.value = 0; // nothing is played back
  let chunks: Float32Array[] = [];
  let stopped = false;
  processor.onaudioprocess = (e) => {
    if (stopped) return;
    const block = downsample(e.inputBuffer.getChannelData(0), context.sampleRate);
    chunks.push(block);
    onLevel(level(block));
    // never hold more than the cap: drop the oldest audio of an utterance that runs on
    while (chunks.reduce((n, c) => n + c.length, 0) > MAX_UTTERANCE_S * TARGET_RATE) chunks.shift();
  };
  node.connect(processor);
  processor.connect(silent);
  silent.connect(context.destination);
  const stop = () => {
    if (stopped) return;
    stopped = true;
    chunks = [];
    processor.onaudioprocess = null;
    try {
      node.disconnect();
      processor.disconnect();
      silent.disconnect();
    } catch {
      /* already disconnected */
    }
    stream.getTracks().forEach((t) => t.stop());
    void context.close();
  };
  stream.getAudioTracks().forEach((t) =>
    t.addEventListener("ended", () => {
      stop();
      onEnded();
    }),
  );
  return {
    take: () => concat(chunks),
    reset: () => {
      chunks = [];
    },
    seconds: () => chunks.reduce((n, c) => n + c.length, 0) / TARGET_RATE,
    stop,
    source,
    startedAt: performance.now(),
  };
}
