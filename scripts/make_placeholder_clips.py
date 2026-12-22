#!/usr/bin/env python3
"""Generate placeholder clips for the sample puzzles (content/clips/sample-<puzzle>-<clip>.wav).

Each clip is 5 seconds: N short blips (N = clip number, so you can tell which clip is
playing), then a little sung-sounding melody whose pitch range differs per puzzle.
Replace these with real isolated-vocal clips.
"""

import math
import random
import struct
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "content" / "clips"
RATE = 16000
SECONDS = 5.0
PUZZLES = 3
CLIPS = 5
BASE_FREQ = {1: 196.0, 2: 262.0, 3: 330.0}  # rough "voice" register per sample puzzle
PENTATONIC = [0, 2, 4, 7, 9, 12, 14]


def voice(freq: float, t: float) -> float:
    """A sine with vibrato and a few harmonics, which sounds vaguely like humming."""
    f = freq * (1 + 0.012 * math.sin(2 * math.pi * 5.5 * t))
    phase = 2 * math.pi * f * t
    return math.sin(phase) + 0.45 * math.sin(2 * phase) + 0.2 * math.sin(3 * phase) + 0.08 * math.sin(5 * phase)


def make_clip(puzzle: int, clip: int) -> list[float]:
    rng = random.Random(puzzle * 100 + clip)
    samples = [0.0] * int(RATE * SECONDS)

    # Clip-number blips.
    for k in range(clip):
        start = int((0.05 + k * 0.14) * RATE)
        for i in range(int(0.07 * RATE)):
            t = i / RATE
            samples[start + i] += 0.35 * math.sin(2 * math.pi * 1320 * t) * math.sin(math.pi * t / 0.07)

    # Melody.
    t0 = 0.05 + clip * 0.14 + 0.25
    while t0 < SECONDS - 0.3:
        dur = rng.choice([0.25, 0.4, 0.5, 0.75])
        dur = min(dur, SECONDS - t0)
        freq = BASE_FREQ[puzzle] * 2 ** (rng.choice(PENTATONIC) / 12)
        start = int(t0 * RATE)
        n = int(dur * RATE)
        for i in range(n):
            t = i / RATE
            env = min(1.0, t / 0.04) * min(1.0, (dur - t) / 0.08)
            samples[start + i] += 0.22 * env * voice(freq, t)
        t0 += dur + 0.04
    return samples


def write_wav(path: Path, samples: list[float]) -> None:
    peak = max(1e-9, max(abs(s) for s in samples))
    scale = 0.85 * 32767 / max(peak, 1.0)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(s * scale)) for s in samples))


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for p in range(1, PUZZLES + 1):
        for c in range(1, CLIPS + 1):
            path = OUT_DIR / f"sample-{p}-{c}.wav"
            write_wav(path, make_clip(p, c))
            print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
