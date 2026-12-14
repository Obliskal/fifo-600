"""
fifo/core.py: the memory of FIFO (600) and the sound it makes.

THE MEMORY (a ring of 600 slots)
  Every page a bot captures becomes one "layer". The memory holds the latest 600:
  layer #601 goes into the slot of #1 (first in, first out), #602 replaces #2, …
  A layer is the 400x600 screenshot turned on its side: the page's top → bottom
  becomes time across the 4-second loop (400 steps of 10 ms) and its left → right
  becomes pitch, from 70 Hz (left edge) to 17 kHz (right edge), in 128 steps.
  Loudness is how far each pixel is from the page's background colour, so text,
  pictures and edges sound and empty space stays quiet.

THE SOUND (master_loop.wav)
  All the layers in the ring are added up and played as 128 sine waves, one per
  pitch step: 80 % exactly as captured, 20 % "tuned". The tuned voice moves every
  sine to the nearest harmonic of a key note (the overtones of a pipe), so the
  noise leans gently towards that note.
  The key follows the circle of fifths, one step per full turn of the memory:
      layers     1 –  600  C
      layers   601 – 1200  G        (the first 150 layers glide slowly from C into G)
      layers  1201 – 1800  D   …    then A, E, B, F#, C#, G#, D#, A#, F and back to C
  Every sine completes a whole number of cycles in 4 s, so the loop is seamless.
"""

import io
import math
import wave

import numpy as np
from PIL import Image

CAPACITY = 600                 # slots in the ring
LOOP_SECONDS = 4.0
RATE = 44100                   # 44.1 kHz, so 17 kHz fits (a 22.05 kHz file stops at 11 kHz)
COLS = 400                     # time steps in the loop (10 ms each)
ROWS = 128                     # pitch steps
F_LOW, F_HIGH = 70.0, 17000.0
THUMB_W, THUMB_H = 40, 60      # a tiny grey copy of every capture, kept with its layer
TUNED_MIX = 0.20               # how much of the sound is the tuned voice
GLIDE = 0.25                   # fraction of a new turn spent gliding into the new key

CIRCLE = ["C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#", "F"]
SEMITONE = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7,
            "G#": 8, "A": 9, "A#": 10, "B": 11}
C2 = 65.40639                  # the key notes sit between C2 (65 Hz) and B2 (123 Hz)


def _loop_safe(freqs):
    """Round to multiples of 0.25 Hz: then every sine ends exactly where it began."""
    return np.maximum(np.round(np.asarray(freqs) * LOOP_SECONDS) / LOOP_SECONDS, 1 / LOOP_SECONDS)


# row 0 = lowest pitch (the page's left edge), spaced evenly on a musical scale
FREQS = F_LOW * (F_HIGH / F_LOW) ** (np.arange(ROWS) / (ROWS - 1))
RAW_FREQS = _loop_safe(FREQS)


def root_hz(key):
    return C2 * 2 ** (SEMITONE[key] / 12)


def tuned_freqs(key):
    """Every pitch moved to the nearest harmonic (1×, 2×, 3× …) of the key note."""
    root = root_hz(key)
    n = np.maximum(1, np.round(FREQS / root))
    return _loop_safe(n * root)


def key_at(total):
    """The key after `total` layers: C for the first 600, then one step round the circle
    of fifths per 600, gliding during the first quarter of each new turn."""
    if total <= 0:
        return {"key": "C", "from": "C", "mix": 1.0, "turn": 0}
    position = (total - 1) / CAPACITY
    turn = int(position)
    frac = position - turn
    key = CIRCLE[turn % 12]
    prev = CIRCLE[(turn - 1) % 12] if turn else key
    if turn == 0 or frac >= GLIDE:
        mix = 1.0
    else:
        x = frac / GLIDE
        mix = x * x * (3 - 2 * x)                 # smoothstep: slow, slow, slow
    return {"key": key, "from": prev, "mix": round(mix, 4), "turn": turn}


# --- capture → layer -----------------------------------------------------------------

def frame_to_layer(jpeg):
    """A 400x600 JPEG → (layer: ROWS×COLS loudness 0-255, thumb: 60×40 grey)."""
    img = Image.open(io.BytesIO(jpeg)).convert("L")
    if img.size != (400, 600):
        img = img.resize((400, 600))
    thumb = np.asarray(img.resize((THUMB_W, THUMB_H), Image.BILINEAR), dtype=np.uint8)
    # resize to ROWS wide (page x → pitch) and COLS tall (page y → time)
    small = np.asarray(img.resize((ROWS, COLS), Image.BOX), dtype=np.float32)
    background = np.bincount(small.astype(np.uint8).ravel(), minlength=256).argmax()
    loud = np.clip(np.abs(small - background) / 255 * 1.8, 0, 1)
    layer = np.round(loud.T * 255).astype(np.uint8)          # (ROWS, COLS)
    return layer, thumb


# --- the ring ------------------------------------------------------------------------

class Ring:
    """600 slots. Layer number n always lives in slot (n - 1) % 600."""

    def __init__(self):
        self.layers = np.zeros((CAPACITY, ROWS, COLS), np.uint8)
        self.thumbs = np.zeros((CAPACITY, THUMB_H, THUMB_W), np.uint8)
        self.layer_no = np.zeros(CAPACITY, np.int64)          # 0 = empty
        self.bot = np.full(CAPACITY, "", dtype="<U32")
        self.host = np.full(CAPACITY, "", dtype="<U100")
        self.total = 0                                        # layers ever ingested

    @property
    def count(self):
        return int(np.count_nonzero(self.layer_no))

    def push(self, layer, thumb, bot, host):
        """Add a layer; returns (slot, number of the layer it evicted or None, its host)."""
        self.total += 1
        slot = (self.total - 1) % CAPACITY
        evicted = int(self.layer_no[slot]) or None
        evicted_host = str(self.host[slot]) if evicted else None
        self.layers[slot] = layer
        self.thumbs[slot] = thumb
        self.layer_no[slot] = self.total
        self.bot[slot] = bot
        self.host[slot] = host[:100]
        return slot, evicted, evicted_host

    def mean(self):
        """Average loudness of the layers in the ring, 0-1, shape (ROWS, COLS)."""
        n = self.count
        if not n:
            return np.zeros((ROWS, COLS), np.float32)
        return self.layers.sum(axis=0, dtype=np.float32) / (n * 255)

    def save(self, path):
        np.savez_compressed(path, layers=self.layers, thumbs=self.thumbs, layer_no=self.layer_no,
                            bot=self.bot, host=self.host, total=np.int64(self.total))

    @classmethod
    def load(cls, path):
        ring = cls()
        try:
            with np.load(path) as f:
                if f["layers"].shape != ring.layers.shape:
                    print(f"ring_buffer.npz has shape {f['layers'].shape}, expected "
                          f"{ring.layers.shape}: starting a new memory", flush=True)
                    return ring
                ring.layers[:] = f["layers"]
                ring.thumbs[:] = f["thumbs"]
                ring.layer_no[:] = f["layer_no"]
                ring.bot[:] = f["bot"]
                ring.host[:] = f["host"]
                ring.total = int(f["total"])
        except FileNotFoundError:
            pass
        return ring


# --- sound -----------------------------------------------------------------------------

def _amplitudes(mean):
    peak = max(float(np.percentile(mean, 99)), 1e-3)          # brightest 1% = full
    amp = np.clip(mean / peak, 0, 1)
    # a busy moment (many loud pitches at once) gets each pitch quieter
    return amp * (0.22 / (1 + amp.sum(axis=0, keepdims=True) * 0.06))


def render(ring):
    """The ring as a seamless 4 s loop: float32 samples between -1 and 1."""
    n = int(RATE * LOOP_SECONDS)
    if not ring.count:
        return np.zeros(n, np.float32)
    amp = _amplitudes(ring.mean()).astype(np.float32)

    # loudness between column centres, wrapping round from the last column to the first
    pos = np.arange(n) / n * COLS - 0.5
    i0 = np.floor(pos).astype(np.int64)
    frac = (pos - i0).astype(np.float32)
    i0 %= COLS
    i1 = (i0 + 1) % COLS

    key = key_at(ring.total)
    banks = [(RAW_FREQS, 1 - TUNED_MIX)]
    if key["mix"] < 1:
        banks.append((tuned_freqs(key["from"]), TUNED_MIX * (1 - key["mix"])))
    banks.append((tuned_freqs(key["key"]), TUNED_MIX * key["mix"]))

    t = np.arange(n) / RATE
    phases = np.random.default_rng(600).uniform(0, 2 * np.pi, ROWS)   # same every run
    out = np.zeros(n, np.float64)
    for r0 in range(0, ROWS, 16):
        rows = slice(r0, r0 + 16)
        envelope = amp[rows, i0] * (1 - frac) + amp[rows, i1] * frac      # (16, n)
        for freqs, weight in banks:
            if weight <= 0:
                continue
            osc = np.sin(2 * np.pi * freqs[rows, None] * t[None, :] + phases[rows, None])
            out += weight * np.einsum("ij,ij->j", envelope, osc)

    # soft limit: normalise, then round off the peaks
    peak = float(np.max(np.abs(out))) or 1.0
    drive = 1.6
    return (np.tanh(out / peak * drive) / math.tanh(drive) * 0.89).astype(np.float32)


def wav_bytes(samples):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def spectral_entropy(samples):
    """0 = one pure tone, 1 = white noise. From the FFT of the whole loop."""
    if not np.any(samples):
        return 0.0
    power = np.abs(np.fft.rfft(samples * np.hanning(len(samples)))) ** 2
    p = power / power.sum()
    p = p[p > 0]
    return float(-(p * np.log2(p)).sum() / np.log2(len(power)))


def composite_jpeg(ring, width=600, height=400):
    """The accumulated memory as a picture: time left → right, pitch low (bottom) → high (top)."""
    mean = ring.mean()
    peak = max(float(np.percentile(mean, 99)), 1e-3)
    grey = np.power(np.clip(mean / peak, 0, 1), 0.8) * 235
    img = Image.fromarray(np.flipud(grey).astype(np.uint8), "L").resize((width, height), Image.BICUBIC)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return buf.getvalue()
