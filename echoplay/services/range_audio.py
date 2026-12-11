"""Seekable, sparse audio cache with prioritized HTTP byte-range requests."""
from urllib.error import HTTPError
from urllib.request import Request
from tempfile import TemporaryFile
import threading

from PySide6.QtCore import QIODevice

from echoplay.services.http_transport import PersistentRangeClient
from echoplay.services.playback import (
    AudioDownloadCancelled,
    AUDIO_READ_TIMEOUT_SECONDS,
    AUDIO_DOWNLOAD_MAX_RETRIES,
    _parse_content_range,
    _is_retryable_audio_error,
)


BLOCK_SIZE = 256 * 1024
MEMORY_CACHE_LIMIT = 4 * 1024 * 1024


class _AudioBlocks:
    """Keep small streams in memory and spill larger streams to a temporary file."""

    def __init__(self, block_size):
        self._block_size = block_size
        self._memory = {}
        self._lengths = {}
        self._offsets = {}
        self._file = None
        self._memory_only = False
        self.received = 0

    def size(self, block):
        return self._lengths.get(block, 0)

    def read(self, block, offset, amount):
        if self._file is None:
            return bytes(memoryview(self._memory[block])[offset:offset + amount])
        self._file.seek(self._offsets[block] + offset)
        return self._file.read(amount)

    @staticmethod
    def _write(file, position, data):
        file.seek(position)
        if file.write(data) != len(data):
            raise OSError("Incomplete write to audio cache")

    def _spill(self):
        file = None
        offsets = {}
        try:
            file = TemporaryFile(mode="w+b", buffering=0)
            for block, data in self._memory.items():
                offset = len(offsets) * self._block_size
                self._write(file, offset, data)
                offsets[block] = offset
        except OSError:
            if file is not None:
                file.close()
            self._memory_only = True
            return
        self._offsets = offsets
        self._file = file
        self._memory.clear()

    def append(self, block, data):
        offset = self.size(block)
        if self._file is None and not self._memory_only and self.received + len(data) > MEMORY_CACHE_LIMIT:
            self._spill()
        if self._file is not None:
            # Allocate file slots in download order, so a seek to the tail does
            # not create a hole the size of the entire stream on disk.
            destination = self._offsets.setdefault(block, len(self._offsets) * self._block_size)
            try:
                self._write(self._file, destination + offset, data)
            except OSError:
                self._memory = {index: bytearray(self.read(index, 0, length))
                                for index, length in self._lengths.items()}
                self._file.close()
                self._file = None
                self._offsets.clear()
                self._memory_only = True
        if self._file is None:
            self._memory.setdefault(block, bytearray()).extend(data)
        self._lengths[block] = offset + len(data)
        self.received += len(data)

    def clear(self):
        if self._file is not None:
            self._file.close()
            self._file = None
        self._memory.clear()
        self._lengths.clear()
        self._offsets.clear()
        self.received = 0


class RangeAudioDevice(QIODevice):
    def __init__(self, stream, parent=None):
        super().__init__(parent)
        self.stream = stream
        self._block_size = max(BLOCK_SIZE, stream.startup_bytes)
        self._condition = threading.Condition()
        self._cancel = threading.Event()
        self._blocks = _AudioBlocks(self._block_size)
        self._size = 0
        self._position = 0
        self._priority = 0
        self._finished = False
        self.player_released = True
        self.producer_done = False
        self._transport = PersistentRangeClient()

    @property
    def total_received(self):
        with self._condition:
            return self._blocks.received

    def isSequential(self):
        return False

    def size(self):
        with self._condition:
            return self._size

    def pos(self):
        with self._condition:
            return self._position

    def _available(self):
        block, offset = divmod(self._position, self._block_size)
        return max(0, self._blocks.size(block) - offset)

    def bytesAvailable(self):
        with self._condition:
            return self._available() + super().bytesAvailable()

    def atEnd(self):
        with self._condition:
            return bool(self._size and self._position >= self._size) or self._cancel.is_set()

    def seek(self, position):
        with self._condition:
            if self._cancel.is_set() or position < 0 or position > self._size:
                return False
            self._position = position
            if position < self._size and not self._available():
                self._priority = position // self._block_size
            self._condition.notify_all()
        return super().seek(position)

    def readData(self, max_size):
        if max_size <= 0:
            return b""
        with self._condition:
            while not self._cancel.is_set():
                if self._size and self._position >= self._size:
                    return b""
                block, offset = divmod(self._position, self._block_size)
                # Decoder probes and cached reads must never wait for another
                # full startup budget. Return data as soon as it is available.
                available = self._available()
                if available:
                    amount = min(max_size, available)
                    result = self._blocks.read(block, offset, amount)
                    self._position += len(result)
                    return result
                if self._finished:
                    return b""
                self._priority = block
                self._condition.notify_all()
                self._condition.wait()
        return b""

    def writeData(self, data):
        return -1

    def cancel(self):
        self._cancel.set()
        self.finish()

    def finish(self):
        with self._condition:
            self._finished = True
            self._condition.notify_all()
        self.readyRead.emit()

    def clear_cached_data(self):
        with self._condition:
            self._blocks.clear()

    def download(self, ready, progress):
        started = False
        next_block = 0
        try:
            while not self._cancel.is_set():
                with self._condition:
                    block = self._priority
                    if block is None or self._complete(block):
                        if self._size:
                            while next_block * self._block_size < self._size and self._complete(next_block):
                                next_block += 1
                            if next_block * self._block_size >= self._size:
                                return self._blocks.received
                        block = next_block
                    self._priority = None
                for received, total in self._fetch_block(block):
                    progress(received, total)
                    if not started and (self._blocks.size(0) >= self.stream.startup_bytes
                                        or received == total):
                        started = True
                        ready()
            raise AudioDownloadCancelled("Audio download cancelled")
        finally:
            self._transport.close()
            self.finish()

    def _complete(self, block):
        expected = min(self._block_size, self._size - block * self._block_size)
        return self._size > 0 and self._blocks.size(block) >= expected

    def _fetch_block(self, block):
        urls = tuple(dict.fromkeys((self.stream.url, *self.stream.backup_urls)))
        for attempt in range(AUDIO_DOWNLOAD_MAX_RETRIES + 1):
            if self._cancel.is_set():
                raise AudioDownloadCancelled("Audio download cancelled")
            with self._condition:
                start = block * self._block_size + self._blocks.size(block)
            end = (block + 1) * self._block_size - 1
            headers = {**self.stream.headers, "Range": f"bytes={start}-{end}"}
            try:
                with self._transport.open(Request(urls[attempt % len(urls)], headers=headers),
                             timeout=AUDIO_READ_TIMEOUT_SECONDS) as response:
                    byte_range = _parse_content_range(response.headers.get("Content-Range", ""))
                    if response.getcode() == 206 and byte_range and byte_range[0] == start:
                        total = byte_range[2]
                    elif response.getcode() == 200 and start == 0:
                        total = int(response.headers.get("Content-Length") or 0)
                    else:
                        raise RuntimeError("Audio server returned an invalid byte range")
                    if not total or (self._size and self._size != total):
                        raise RuntimeError("Audio stream size is missing or changed")
                    with self._condition:
                        self._size = total
                        self._condition.notify_all()
                    remaining = min(end + 1, total) - start
                    close_after_read = response.getcode() == 200 and total > remaining
                    while remaining > 0:
                        if self._cancel.is_set():
                            raise AudioDownloadCancelled("Audio download cancelled")
                        # Stop exactly at the estimated startup budget before
                        # reading more, including low-bitrate audio streams.
                        chunk_size = min(16384, remaining)
                        if block == 0:
                            budget_remaining = self.stream.startup_bytes - self._blocks.size(block)
                            if budget_remaining > 0:
                                chunk_size = min(chunk_size, budget_remaining)
                        chunk = response.read1(chunk_size)
                        if not chunk:
                            raise OSError("Audio range ended prematurely")
                        with self._condition:
                            self._blocks.append(block, chunk)
                            remaining -= len(chunk)
                            self._condition.notify_all()
                            received = self._blocks.received
                            # Interrupt a background block for a decoder/seek request.
                            preempt = self._priority not in (None, block)
                        self.readyRead.emit()
                        yield received, total
                        if preempt:
                            self._transport.close()
                            return
                    if close_after_read:
                        self._transport.close()
                return
            except AudioDownloadCancelled:
                raise
            except Exception as exc:
                self._transport.close()
                if isinstance(exc, HTTPError):
                    exc.close()
                if not _is_retryable_audio_error(exc) or attempt == AUDIO_DOWNLOAD_MAX_RETRIES:
                    raise
                if self._cancel.wait(min(0.25 * 2 ** attempt, 2)):
                    raise AudioDownloadCancelled("Audio download cancelled")
