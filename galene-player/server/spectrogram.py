"""Сонограма з аудіофайлу в PNG: ffmpeg → потік PCM 16 кГц → numpy (усереднення всіх вікон у кожному стовпці).

Залежність: лише numpy (PNG пишемо вручну через zlib). Пам'ять не залежить від довжини файлу:
звук читається шматками по кількості семплів на один піксель по горизонталі.
"""
from __future__ import annotations

import struct
import subprocess
import zlib
from pathlib import Path

import numpy as np

SR = 16000
NFFT = 512                      # вікно 32 мс, крок 16 мс
HOP = 256
FMIN, FMAX = 80.0, 8000.0       # смуга мовлення; шкала частот логарифмічна
DRANGE = 70.0                   # динамічний діапазон, дБ нижче піку
# опорні кольори (схоже на viridis): темно-фіолетовий → синій → зелений → жовтий
_STOPS = np.array([[68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37]], dtype=np.float32)


def _row_matrix(height: int) -> np.ndarray:
    """Матриця (height × бінів): усереднення бінів FFT у смуги з логарифмічною шкалою частот."""
    nb = NFFT // 2 + 1
    df = SR / NFFT
    edges = np.geomspace(FMIN, FMAX, height + 1)
    m = np.zeros((height, nb), dtype=np.float32)
    for i in range(height):
        lo = int(edges[i] // df)
        hi = max(lo + 1, int(np.ceil(edges[i + 1] / df)))
        m[i, lo:min(hi, nb)] = 1.0 / (min(hi, nb) - lo)
    return m


def _png(rgb: np.ndarray) -> bytes:
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def make_spectrogram(src: Path, dst: Path, duration: float, width: int, height: int,
                     ffmpeg: str = "ffmpeg", timeout: int = 1800) -> bool:
    """Малює сонограму `src` у `dst` (PNG). width — бажана ширина в пікселях (фактична може бути трохи меншою)."""
    total = int(duration * SR)
    if total < NFFT:
        return False
    col = max(int(np.ceil(total / max(width, 1))), NFFT)          # семплів на піксель
    proc = subprocess.Popen([ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
                             "-ar", str(SR), "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    win = np.hanning(NFFT).astype(np.float32)
    rows = _row_matrix(height)
    cols: list[np.ndarray] = []
    try:
        while True:
            b = proc.stdout.read(col * 2)
            if not b:
                break
            x = np.frombuffer(b[: len(b) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
            if len(x) < NFFT:
                x = np.pad(x, (0, NFFT - len(x)))
            n = 1 + (len(x) - NFFT) // HOP
            frames = np.lib.stride_tricks.as_strided(x, (n, NFFT), (x.strides[0] * HOP, x.strides[0])) * win
            power = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).mean(axis=0)
            cols.append(rows @ power)
        proc.wait(timeout=timeout)
    finally:
        if proc.poll() is None:
            proc.kill()
    if not cols or proc.returncode not in (0, None):
        return False
    db = 10 * np.log10(np.stack(cols, axis=1) + 1e-12)               # (height, columns)
    top = np.percentile(db, 99.5)                                    # опорний рівень: майже пік (щоб один клік не затемнив усе)
    level = np.clip((db - (top - DRANGE)) / DRANGE, 0, 1)[::-1]      # низькі частоти внизу
    pos = level * (len(_STOPS) - 1)
    i0 = np.clip(np.floor(pos).astype(int), 0, len(_STOPS) - 2)
    frac = (pos - i0)[..., None]
    rgb = (_STOPS[i0] * (1 - frac) + _STOPS[i0 + 1] * frac).astype(np.uint8)
    part = dst.with_name(dst.name + ".part")
    part.write_bytes(_png(rgb))
    part.replace(dst)
    return True
