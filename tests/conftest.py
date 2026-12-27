"""Fixtures: a simulated panel and original server around a real proxy."""

import asyncio
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture(autouse=True)
def _env(enable_custom_integrations, socket_enabled):
    """Load the custom integration and allow local sockets."""


def frame(command: int, content: bytes = b"") -> bytes:
    body = bytes([len(content) + 1, command]) + content
    checksum = 0xFF
    for byte in body:
        checksum ^= byte
    return body + bytes([checksum])


def status(**changes: int) -> bytes:
    """Partial status content of an idle, partitioned AMT 2018 E/EG."""
    content = bytearray(43)
    content[18], content[19], content[20] = 0x1E, 0x77, 0x01
    for key, value in changes.items():
        content[int(key[1:])] = value
    return bytes(content)


def event(qualifier: int, code: int, partition: int, zone: int) -> bytes:
    digits = f"{qualifier}{code:03}{partition:02}{zone:03}"
    return bytes([0x11, 1, 2, 3, 4, 1, 8]) + bytes(int(d) or 10 for d in digits)


class Peer:
    """One end of the relay, recording what it receives."""

    def __init__(self) -> None:
        self.received = b""
        self.on_data = None
        self.writer = None

    async def handle(self, reader, writer):
        self.writer = writer
        while data := await reader.read(4096):
            self.received += data
            if self.on_data:
                self.on_data(data)

    def send(self, data: bytes) -> None:
        self.writer.write(data)

    async def wait_for(self, data: bytes) -> None:
        async with asyncio.timeout(3):
            while data not in self.received:
                await asyncio.sleep(0.01)
