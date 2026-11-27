"""Чтение файла через ffmpeg → кадры PCM → аудиотрек для aiortc (в реальном времени)."""
from __future__ import annotations

import asyncio
import fractions
import shutil
import time

import av
import numpy as np
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack

RATE = 48000
CHANNELS = 2
FRAME = 960                                    # 20 мс
FRAME_BYTES = FRAME * CHANNELS * 2
FRAME_SEC = FRAME / RATE
SILENCE = bytes(FRAME_BYTES)
TIME_BASE = fractions.Fraction(1, RATE)


def patch_opus(bitrate: int) -> None:
    """aiortc кодирует Opus в режиме «voip» — для музыки и записей берём режим «audio» и свой битрейт."""
    from aiortc.codecs import opus

    if getattr(opus.OpusEncoder, "_patched", False):
        return
    orig = opus.OpusEncoder.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        self.codec.bit_rate = bitrate
        self.codec.options = {"application": "audio"}

    opus.OpusEncoder.__init__ = init
    opus.OpusEncoder._patched = True


class Pump:
    """Запускает ffmpeg с позиции start (до end) и складывает кадры в очередь (≈1,5 с вперёд).
    None в очереди — конец файла. delivered — сколько кадров реально отдано в эфир."""

    def __init__(self, path: str, start: float, end: float | None, ffmpeg: str = "ffmpeg", depth: int = 75):
        self.path, self.start, self.end, self.ffmpeg = path, max(0.0, start), end, ffmpeg
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=depth)
        self.delivered = 0
        self.eof = False
        self.error = ""
        self._proc: asyncio.subprocess.Process | None = None
        self._err = b""
        self.task = asyncio.ensure_future(self._run())

    def command(self) -> list[str]:
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-err_detect", "ignore_err",
               "-ss", f"{self.start:.3f}", "-i", self.path, "-map", "0:a:0", "-vn", "-sn", "-dn"]
        if self.end is not None:
            cmd += ["-t", f"{max(self.end - self.start, 0.02):.3f}"]
        cmd += ["-f", "s16le", "-acodec", "pcm_s16le", "-ac", str(CHANNELS), "-ar", str(RATE), "-"]
        nice = shutil.which("nice")
        return [nice, "-n", "5"] + cmd if nice else cmd

    async def _drain(self, stream) -> None:
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            self._err = (self._err + chunk)[-2000:]

    async def _run(self) -> None:
        drain = None
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.command(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            drain = asyncio.ensure_future(self._drain(self._proc.stderr))
            while True:
                try:
                    data = await self._proc.stdout.readexactly(FRAME_BYTES)
                except asyncio.IncompleteReadError as e:
                    if e.partial:
                        await self.queue.put(e.partial.ljust(FRAME_BYTES, b"\0"))
                    break
                await self.queue.put(data)
            rc = await self._proc.wait()
            if drain:
                await asyncio.wait([drain], timeout=1)
            if rc != 0 and self.delivered == 0 and self.queue.empty():
                tail = self._err.decode("utf-8", "replace").strip().splitlines()
                self.error = tail[-1][:200] if tail else f"ffmpeg завершился с кодом {rc}"
            self.eof = True
            await self.queue.put(None)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            self.eof = True
            try:
                self.queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        finally:
            if drain and not drain.done():
                drain.cancel()
            if self._proc and self._proc.returncode is None:
                try:
                    self._proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(self._proc.wait(), 2)
                except Exception:  # noqa: BLE001
                    pass

    def pull(self):
        """Следующий кадр: bytes | None (конец файла) | b'' (буфер пуст — отдать тишину)."""
        try:
            item = self.queue.get_nowait()
        except asyncio.QueueEmpty:
            return b""
        if item is not None:
            self.delivered += 1
        return item

    @property
    def position(self) -> float:
        return self.start + self.delivered * FRAME_SEC

    async def close(self) -> None:
        if not self.task.done():
            self.task.cancel()
        try:
            await self.task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


def apply_gain(pcm: bytes, gain: float) -> bytes:
    if abs(gain - 1.0) < 0.005:
        return pcm
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) * gain
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


class PlayerTrack(MediaStreamTrack):
    """Аудиотрек для aiortc. Кадры берёт у source.pull_frame() ровно в темпе реального времени."""

    kind = "audio"

    def __init__(self, source):
        super().__init__()
        self.source = source
        self._start: float | None = None
        self._n = 0

    async def recv(self):
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        if self._start is None:
            self._start = now
        else:
            self._n += 1
            delay = self._start + self._n * FRAME_SEC - now
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -0.5:                      # сильно отстали (пауза цикла событий): не «догоняем» пачкой кадров
                self._start = now - self._n * FRAME_SEC
        try:
            pcm = self.source.pull_frame()
        except Exception:  # noqa: BLE001
            pcm = SILENCE
        frame = av.AudioFrame.from_ndarray(np.frombuffer(pcm, dtype=np.int16).reshape(1, -1), format="s16", layout="stereo")
        frame.sample_rate = RATE
        frame.pts = self._n * FRAME
        frame.time_base = TIME_BASE
        return frame
