#!/usr/bin/env python3
"""An original ambient score for the drivingfalcon promo videos, synthesized from scratch with numpy.

Slow additive synth pads, a soft plucked arpeggio, a rising whoosh and a low boom on the lightspeed
jump, a little whale song for the purrgil, and a long tail on the end card. No samples, no borrowed
melodies: just sine waves, filtered noise and a D-major-ish chord loop at 72 bpm.

tools/video.py calls compose() with the timing of the scenes it rendered.
"""
import wave

import numpy as np

SR = 48000
BEAT = 60 / 72.0
RNG = np.random.default_rng(1977)

#            bass, pad voicing (midi),     arpeggio tones (midi)
CHORDS = {
    "D":    (38, [50, 57, 61, 64, 66], [62, 66, 69, 73, 76]),   # Dmaj9
    "Bm":   (35, [47, 54, 57, 61, 62], [59, 62, 66, 69, 73]),   # Bm9
    "G":    (43, [55, 59, 62, 66, 69], [62, 66, 67, 71, 74]),   # Gmaj9
    "Em":   (40, [52, 55, 59, 62, 66], [64, 67, 71, 74, 78]),   # Em9
    "Asus": (45, [57, 59, 64, 66, 69], [64, 69, 71, 76, 78]),   # A6/9 sus
    "Glyd": (43, [55, 59, 61, 62, 66], [67, 71, 73, 74, 78]),   # G with a raised 4th: the hyperspace lift
}
ARP = [0, 1, 2, 3, 4, 3, 2, 1]


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12.0)


def smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def env(n, a, r):
    """Attack a seconds, hold, release r seconds at the end (both eased)."""
    t = np.arange(n) / SR
    return smooth(t / max(a, 1e-4)) * smooth((n / SR - t) / max(r, 1e-4))


def pan(x, p):
    """Mono → stereo with an equal-power pan, p in [-1, 1]."""
    a = (p + 1) * np.pi / 4
    return np.stack([x * np.cos(a), x * np.sin(a)], axis=1)


def stft_filter(x, gain):
    """Time-varying filter: gain(times, freqs) → (frames, bins) multiplier. Hann overlap-add."""
    nfft, hop = 2048, 512
    win = np.hanning(nfft)
    pad = np.concatenate([np.zeros(nfft), x, np.zeros(nfft)])
    nfr = (len(pad) - nfft) // hop + 1
    idx = np.arange(nfft)[None, :] + hop * np.arange(nfr)[:, None]
    spec = np.fft.rfft(pad[idx] * win, axis=1)
    times = (np.arange(nfr) * hop + nfft / 2 - nfft) / SR
    spec *= gain(times[:, None], np.fft.rfftfreq(nfft, 1 / SR)[None, :])
    frames = np.fft.irfft(spec, n=nfft, axis=1) * win
    out, norm = np.zeros(len(pad)), np.zeros(len(pad))
    for i in range(nfr):
        out[i * hop:i * hop + nfft] += frames[i]
        norm[i * hop:i * hop + nfft] += win ** 2
    out /= np.maximum(norm, 1e-3)
    return out[nfft:nfft + len(x)]


class Bus:
    def __init__(self, n):
        self.x = np.zeros((n, 2))

    def add(self, sig, t0):
        i0 = int(round(t0 * SR))
        if sig.ndim == 1:
            sig = pan(sig, 0.0)
        a, b = max(i0, 0), min(i0 + len(sig), len(self.x))
        if b > a:
            self.x[a:b] += sig[a - i0:b - i0]


# ------------------------------------------------------------------ instruments
def pad_note(m, dur, bright, amp):
    """Three detuned additive saw-ish voices; bright(t) sets how fast the partials roll off."""
    n = int(dur * SR)
    t = np.arange(n) / SR
    b = np.maximum(bright(t), 0.3)
    out = np.zeros((n, 2))
    for cents, p in ((-7, -0.6), (0, 0.0), (7, 0.6)):
        f = hz(m) * 2 ** (cents / 1200)
        voice = np.zeros(n)
        for k in range(1, 18):
            if f * k > 7000:
                break
            voice += np.sin(2 * np.pi * f * k * t + RNG.uniform(0, 6.283)) * np.exp(-(k - 1) / b) / k
        out += pan(voice, p)
    lfo = 1 + 0.18 * np.sin(2 * np.pi * RNG.uniform(0.08, 0.2) * t + RNG.uniform(0, 6.283))
    return out * (amp * lfo * env(n, 1.8, 2.6))[:, None]


def bass_note(m, dur, amp):
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * hz(m) * t) + 0.25 * np.sin(4 * np.pi * hz(m) * t)
    return x * amp * env(n, 1.2, 1.8)


def pluck(m, vel):
    n = int(2.4 * SR)
    t = np.arange(n) / SR
    f = hz(m)
    x = (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) * np.exp(-t / 0.25)
         + 0.08 * np.sin(6 * np.pi * f * t) * np.exp(-t / 0.12))
    return x * vel * np.exp(-t / 0.55) * smooth(t / 0.004)


def bell(m, amp):
    n = int(5 * SR)
    t = np.arange(n) / SR
    f = hz(m)
    x = sum(a * np.sin(2 * np.pi * f * r * t) * np.exp(-t / d)
            for r, a, d in ((1, 1.0, 1.8), (2.76, 0.35, 0.9), (5.4, 0.12, 0.4)))
    return x * amp * smooth(t / 0.006)


def whale(t0, m0, m1, dur, amp):
    """A slow, low glide with vibrato: the purrgil singing back."""
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = hz(m0) * (hz(m1) / hz(m0)) ** smooth(t / dur) * (1 + 0.012 * np.sin(2 * np.pi * 4.2 * t))
    ph = 2 * np.pi * np.cumsum(f) / SR
    x = (np.sin(ph) + 0.35 * np.sin(2 * ph) + 0.1 * np.sin(3 * ph)) * amp * env(n, 0.7, 1.4)
    return x


def whoosh(dur, amp):
    """Noise through a band-pass that sweeps up from 150 Hz to 6 kHz as it swells for dur seconds,
    then dies away quickly under the boom."""
    n = int((dur + 0.6) * SR)
    def gain(tt, ff):
        p = np.clip(tt / dur, 0, 1)
        fc = 150 * (6000 / 150) ** (p ** 1.4)
        tail = np.exp(-np.maximum(tt - dur, 0) / 0.12)
        return np.exp(-0.5 * (np.log2(np.maximum(ff, 1) / fc) / 0.7) ** 2) * p ** 2.2 * tail
    left = stft_filter(RNG.standard_normal(n), gain)
    right = stft_filter(RNG.standard_normal(n), gain)
    s = np.stack([left, right], axis=1)
    return s / (np.abs(s).max() + 1e-9) * amp


def downsweep(dur, amp):
    n = int(dur * SR)
    def gain(tt, ff):
        p = np.clip(tt / dur, 0, 1)
        fc = 3000 * (250 / 3000) ** p
        return np.exp(-0.5 * (np.log2(np.maximum(ff, 1) / fc) / 0.8) ** 2) * (1 - p) ** 1.5 * smooth(p / 0.2)
    s = np.stack([stft_filter(RNG.standard_normal(n), gain) for _ in range(2)], axis=1)
    return s / (np.abs(s).max() + 1e-9) * amp


def boom(amp):
    n = int(4.5 * SR)
    t = np.arange(n) / SR
    f = 30 + 52 * np.exp(-t / 0.3)
    sub = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 1.3) * smooth(t / 0.01)
    rumble = stft_filter(RNG.standard_normal(n), lambda tt, ff: np.exp(-ff / 180.0)) * np.exp(-t / 0.5) * smooth(t / 0.03)
    rumble /= np.abs(rumble).max() + 1e-9
    return (sub * 0.9 + rumble * 0.45) * amp


def air(dur, amp):
    """Soft high shimmer for the hyperspace tunnel."""
    n = int(dur * SR)
    t = np.arange(n) / SR
    tones = sum(np.sin(2 * np.pi * hz(m) * t + i) * (1 + 0.5 * np.sin(2 * np.pi * (0.7 + 0.3 * i) * t)) / 3
                for i, m in enumerate((79, 83, 86, 90)))
    hiss = stft_filter(RNG.standard_normal(n), lambda tt, ff: np.exp(-0.5 * (np.log2(np.maximum(ff, 1) / 2500) / 0.9) ** 2))
    hiss /= np.abs(hiss).max() + 1e-9
    return (tones * 0.25 + hiss * 0.3) * amp * env(n, 0.4, 0.8)


def reverb(x, seconds=4.0, seed=7):
    """Convolution with decaying, gently darkening stereo noise."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    out = np.zeros_like(x)
    m = 1 << int(np.ceil(np.log2(len(x) + n)))
    for ch in range(2):
        ir = rng.standard_normal(n) * np.exp(-t * 6.9 / seconds)
        spec = np.fft.rfft(ir)
        freqs = np.fft.rfftfreq(n, 1 / SR)
        ir = np.fft.irfft(spec / (1 + (freqs / 3500.0) ** 2), n=n)
        ir[:int(0.012 * SR)] *= np.linspace(0, 1, int(0.012 * SR))
        ir /= np.sqrt(np.sum(ir ** 2))
        out[:, ch] = np.fft.irfft(np.fft.rfft(x[:, ch], m) * np.fft.rfft(ir, m), m)[:len(x)]
    return out


def delay(x, d, fb, taps=6):
    out = x.copy()
    k = int(d * SR)
    for i in range(1, taps):
        if i * k >= len(x):
            break
        src = x[:-i * k] * fb ** i
        if i % 2:
            src = src[:, ::-1]                       # ping-pong
        out[i * k:] += src
    return out


# ------------------------------------------------------------------ composition
def at(points, t, default):
    """Step function lookup: points = [(time, value), ...] sorted by time."""
    v = default
    for pt, pv in points:
        if t >= pt:
            v = pv
    return v


def compose(duration, plan, path):
    """Render the score to a 16-bit stereo WAV.

    plan keys: chords [(t, name)], arp [(t, notes_per_beat, level)], spool / hyper / exit (seconds or
    None), whales [t], end (end-card start) and chime (time of the end-card text).
    """
    n = int(round(duration * SR))
    dry, wet = Bus(n), Bus(n)
    chords = plan["chords"]
    spool, hyper, exit_ = plan.get("spool"), plan.get("hyper"), plan.get("exit")

    def bright(t):                                   # pads close down while the jump spools, open in hyperspace
        if hyper is None:
            return np.full_like(t, 3.2)
        s0 = spool if spool is not None else hyper - 1.5
        e0 = exit_ if exit_ is not None else hyper + 3.0
        return np.interp(t, [s0, hyper - 0.05, hyper + 0.5, e0 - 0.2, e0 + 1.5], [3.2, 1.2, 5.0, 5.0, 3.2])

    for i, (t0, name) in enumerate(chords):
        t1 = chords[i + 1][0] if i + 1 < len(chords) else duration
        last = i + 1 == len(chords)
        start, stop = max(0.0, t0 - 0.4), (duration if last else t1 + 2.2)
        bass, voicing, _ = CHORDS[name]
        for j, m in enumerate(voicing):
            note = pad_note(m, stop - start, lambda tt, s=start: bright(tt + s), 0.05)
            dry.add(note * 0.55, start)
            wet.add(note * 0.9, start)
        dry.add(pan(bass_note(bass, stop - start, 0.08), 0.0), start)

    # arpeggio on a fixed beat grid so the pulse never drifts across scene cuts
    step_i, k = 0, 0
    while True:
        tk = k * BEAT / 4
        rate, level = at([(p[0], p[1:]) for p in plan["arp"]], tk, (0, 0))
        if tk >= duration - 1.5:
            break
        if rate and k % (4 // rate) == 0:
            tones = CHORDS[at(chords, tk, chords[0][1])][2]
            m = tones[ARP[step_i % len(ARP)]]
            vel = level * (1.0 if step_i % 4 == 0 else 0.78) * RNG.uniform(0.85, 1.05)
            if rate == 4:
                vel *= 0.75
            note = pan(pluck(m, vel), 0.35 if step_i % 2 else -0.35)
            dry.add(note, tk)
            wet.add(note * 0.7, tk)
            step_i += 1
        k += 1

    if hyper is not None:
        s0 = spool if spool is not None else hyper - 1.6
        w = whoosh(hyper - s0, 0.32)
        dry.add(w, s0)
        wet.add(w * 0.6, s0)
        b = pan(boom(0.75), 0.0)
        dry.add(b, hyper)
        wet.add(b * 0.5, hyper)
        if exit_ is not None:
            a = air(exit_ - hyper + 0.6, 0.12)
            dry.add(pan(a, 0.0), hyper)
            wet.add(pan(a, 0.0), hyper)
            d = downsweep(1.1, 0.12)
            dry.add(d, exit_ - 0.1)
            wet.add(d, exit_ - 0.1)
    for i, tw in enumerate(plan.get("whales", [])):
        m0, m1 = [(50, 45), (45, 52), (52, 47), (47, 50)][i % 4]
        s = whale(tw, m0, m1, 3.2, 0.06)
        dry.add(pan(s, -0.4 if i % 2 else 0.4) * 0.4, tw)
        wet.add(pan(s, 0.0) * 1.2, tw)
    if plan.get("chime") is not None:
        for m, dt, a in ((74, 0.0, 0.05), (81, 0.9, 0.035), (78, 1.8, 0.03)):
            s = pan(bell(m, a), 0.25 if m == 81 else -0.2)
            dry.add(s, plan["chime"] + dt)
            wet.add(s * 1.4, plan["chime"] + dt)

    music = dry.x + reverb(delay(wet.x, BEAT * 0.75, 0.35), 4.5) * 0.55
    if hyper is not None:                            # duck the music under the boom a touch
        t = np.arange(n) / SR
        duck = 1 - 0.35 * np.exp(-np.maximum(t - hyper, 0) / 1.2) * smooth((t - hyper + 0.3) / 0.3)
        music *= duck[:, None]
    t = np.arange(n) / SR
    music *= (smooth(t / 1.5) * smooth((duration - t) / 2.5))[:, None]
    rms = np.sqrt(np.mean(music ** 2)) + 1e-9
    music *= 0.11 / rms                              # about -19 dBFS RMS
    music = np.tanh(music * 1.3) / 1.3
    music *= min(1.0, 0.94 / (np.abs(music).max() + 1e-9))
    pcm = (music * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return path


if __name__ == "__main__":                           # quick listen: python3 tools/score.py out.wav
    import sys
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 tools/score.py OUT.wav")
    out = sys.argv[1]
    compose(40.0, dict(chords=[(0, "D"), (7, "Bm"), (13, "G"), (19, "Asus"), (25, "Glyd"), (29, "D"), (35, "D")],
                       arp=[(0, 0, 0), (6, 2, 0.22), (22, 0, 0), (29, 4, 0.2), (35, 0, 0)],
                       spool=20.5, hyper=23.0, exit=26.0, whales=[30, 33], end=35, chime=35.5), out)
    print("wrote", out)
