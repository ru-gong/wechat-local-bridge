#!/usr/bin/env python3
"""Transcribe a short audio file with SenseVoiceSmall (FunASR). Usage: transcribe.py <audio> [out.txt]
Loads audio with soundfile (no ffmpeg/torchcodec needed), resamples to 16k mono if required."""
import re, sys, time
from pathlib import Path
MODEL = Path(__file__).resolve().parent / "model" / "SenseVoiceSmall"
def load_wave(path):
    import numpy as np, soundfile as sf
    d, sr = sf.read(path, always_2d=False)
    if getattr(d, "ndim", 1) > 1:
        d = d.mean(axis=1)
    d = d.astype("float32")
    if sr != 16000:
        # soxr via librosa if available, else scipy resample_poly
        try:
            import librosa
            d = librosa.resample(d, orig_sr=sr, target_sr=16000).astype("float32")
        except Exception:
            from scipy.signal import resample_poly
            import math
            g = math.gcd(int(sr), 16000)
            d = resample_poly(d, 16000//g, int(sr)//g).astype("float32")
    return d
def main():
    if len(sys.argv) < 2:
        print("usage: transcribe.py <audio> [out.txt]", file=sys.stderr); return 2
    audio = sys.argv[1]
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(audio).with_suffix(".txt")
    t0 = time.time()
    from funasr import AutoModel
    model = AutoModel(model=str(MODEL), device="cpu", disable_update=True, disable_pbar=True)
    t_load = time.time() - t0
    wave = load_wave(audio)
    t1 = time.time()
    res = model.generate(input=wave, language="zh", use_itn=True)
    t_gen = time.time() - t1
    raw = res[0].get("text", "") if res else ""
    text = re.sub(r"<\|[^|]*\|>", "", raw).strip()
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"[load={t_load:.1f}s transcribe={t_gen:.1f}s raw={raw!r} out={out}]", file=sys.stderr)
    return 0
if __name__ == "__main__":
    raise SystemExit(main())
