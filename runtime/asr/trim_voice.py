#!/usr/bin/env python3
"""Trim silence from a scrcpy-recorded wav. Usage: trim_voice.py <raw.wav> <trim.wav>
Prints: peak=.. rms=.. segment=start-end trim_duration=..
Exits 3 if the recording is (near-)silent, 4 if no segment passes the threshold."""
import sys
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly
import math

def main():
    raw_path, trim_path = sys.argv[1], sys.argv[2]
    d, sr = sf.read(raw_path, always_2d=True)
    mono = d.mean(axis=1).astype(np.float64)
    peak = float(np.abs(mono).max()) if len(mono) else 0.0
    rms_all = float(np.sqrt((mono ** 2).mean())) if len(mono) else 0.0
    print(f"peak={peak:.4f} rms={rms_all:.5f} sr={sr} channels={d.shape[1]} raw_duration={len(mono)/sr:.2f}s")
    if peak < 0.01:
        print("ERROR: recording is silent (peak<0.01). Check --audio-source=playback (output source records silence for WeChat).", file=sys.stderr)
        return 3
    win = max(1, int(sr * 0.02))  # 20ms windows
    n = len(mono) // win
    if n == 0:
        print("ERROR: recording too short.", file=sys.stderr); return 4
    rms = np.array([np.sqrt((mono[i*win:(i+1)*win] ** 2).mean()) for i in range(n)])
    thr = 0.02
    idx = np.where(rms > thr)[0]
    if len(idx) == 0:
        print(f"ERROR: no 20ms window above RMS threshold {thr} (peak={peak:.4f}); voice may not have played.", file=sys.stderr)
        return 4
    start = max(0.0, idx[0] * 0.02 - 0.15)
    end = min(len(mono) / sr, (idx[-1] + 1) * 0.02 + 0.20)
    print(f"segment={start:.2f}-{end:.2f}s trim_duration={end-start:.2f}s threshold_rms={thr}")
    seg = mono[int(start*sr):int(end*sr)].astype(np.float32)
    if sr != 16000:
        g = math.gcd(int(sr), 16000)
        seg = resample_poly(seg, 16000 // g, int(sr) // g).astype(np.float32)
    sf.write(trim_path, seg, 16000, subtype="PCM_16")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
