"""Transparent proxy between an AMT panel and its original server.

The panel connects to Home Assistant instead of the Intelbras server. Every byte
is relayed to the original server and back, so that server keeps working, and
Home Assistant learns the alarm state from the same connection in three ways:

* Contact ID events the panel reports (0xB0/0xB4/0xB5);
* status replies the panel sends when the official app asks for them;
* optionally, its own partial status requests (0x5A), sent only while the server
  has no command in progress. Their replies are not relayed.

Relaying has priority: if the traffic cannot be understood, the connection falls
back to a plain byte relay.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
import logging
from typing import Any

from .const import (
    CMD_CONNECTION_INFO,
    CMD_STATUS_PARTIAL,
    DATA_AC_POWER,
    DATA_ALARM_ACTIVE,
    DATA_ARMED,
    DATA_AUX_OVERLOAD,
    DATA_BATTERY_ABSENT,
    DATA_BATTERY_CONNECTED,
    DATA_BATTERY_LEVEL,
    DATA_BATTERY_LOW,
    DATA_BATTERY_SHORT,
    DATA_COMM_FAILURE,
    DATA_CONNECTED,
    DATA_FIRMWARE,
    DATA_MAX_ZONES,
    DATA_MODEL_ID,
    DATA_MODEL_NAME,
    DATA_PARTITIONS,
    DATA_PGMS,
    DATA_PHONE_LINE_CUT,
    DATA_PROBLEM,
    DATA_SIREN,
    DATA_SIREN_SHORT,
    DATA_SIREN_WIRE_CUT,
    DATA_STAY,
    DATA_TRIGGERED,
    DATA_ZONES_BYPASSED,
    DATA_ZONES_BYPASSED_COUNT,
    DATA_ZONES_LOW_BATTERY,
    DATA_ZONES_OPEN,
    DATA_ZONES_OPEN_COUNT,
    DATA_ZONES_SHORT_CIRCUIT,
    DATA_ZONES_TAMPER,
    DATA_ZONES_VIOLATED,
    DATA_ZONES_VIOLATED_COUNT,
    FRAME_ACK,
    FRAME_HEARTBEAT,
    FRAME_START,
    MAX_ZONES_LOW_BATTERY,
    MAX_ZONES_PROXY,
    MAX_ZONES_SHORT_CIRCUIT,
    MAX_ZONES_TAMPER,
    NACK_WRONG_PASSWORD,
    PARTIAL_MODEL_NAMES,
)
from .server import (
    AMTConnectionError,
    AMTNackError,
    AMTProtocolError,
    AMTServer,
    AMTServerError,
)

_LOGGER = logging.getLogger(__name__)

CMD_DATETIME = 0x80
CMD_EVENT = 0xB0
CMD_EVENT_DATED = 0xB4
CMD_EVENT_PHOTO = 0xB5
EVENT_COMMANDS = {CMD_EVENT, CMD_EVENT_DATED, CMD_EVENT_PHOTO}
# Frames the panel sends on its own, i.e. never a reply to a command.
PANEL_INITIATED = EVENT_COMMANDS | {CMD_CONNECTION_INFO, CMD_DATETIME}
# Contents that carry no password and are safe to show in the debug log.
LOGGABLE_COMMANDS = PANEL_INITIATED | {FRAME_START}

PARTIAL_STATUS_SIZE = 43

UPSTREAM_CONNECT_TIMEOUT = 10
COMMAND_TIMEOUT = 5  # our own command: also the longest the server is delayed
SERVER_COMMAND_TIMEOUT = 10  # when to stop waiting for the reply to the server
PARTIAL_FRAME_TIMEOUT = 2
IDLE_TIMEOUT = 600
SETTLE_TIME = 5  # quiet time after identification before our first command
ALARM_LATCH_TIME = 30
MAX_POLL_FAILURES = 3

ALARM_CODES = {
    100: "Emergência médica",
    110: "Incêndio",
    120: "Pânico audível",
    121: "Senha de coação",
    122: "Pânico silencioso",
    130: "Disparo de zona",
    131: "Disparo de cerca elétrica",
    133: "Disparo de zona 24h",
    134: "Alarme de porta aberta",
    145: "Tamper do teclado",
    146: "Disparo silencioso",
    147: "Falha de supervisão RF",
    164: "Disparo por inatividade",
}
ZONE_ALARM_CODES = {130, 131, 133, 134, 146}
ARM_CODES = {
    401: "Usuário",
    403: "Automático",
    407: "Remoto (app)",
    408: "Uma tecla",
    409: "Controle remoto",
    415: "Entrada liga",
    419: "Alexa",
    456: "Arme parcial",
}
STAY_CODE = 456
OTHER_CODES = {
    301: "Rede elétrica",
    302: "Bateria principal baixa",
    311: "Bateria principal ausente",
    321: "Sirene",
    351: "Linha telefônica",
    354: "Falha ao comunicar evento",
    383: "Tamper de sensor",
    384: "Bateria baixa de sensor",
    461: "Senha incorreta",
    570: "Anulação de zona",
    573: "Anulação por disparo",
    602: "Teste periódico",
}

EVENT_TYPES = [
    "armed",
    "armed_stay",
    "disarmed",
    "alarm",
    "alarm_restored",
    "other",
    "other_restored",
]


@dataclass(frozen=True)
class PanelEvent:
    """A decoded Contact ID event."""

    type: str
    code: int
    qualifier: int
    partition: int
    zone_user: int
    description: str

    def as_dict(self) -> dict[str, Any]:
        """Return the event as a plain dict."""
        return asdict(self)


def parse_event(content: bytes) -> PanelEvent | None:
    """Decode [channel][account x4][01 08][qualifier][code x3][part x2][zone x3].

    Each digit takes one byte, with zero sent as 0x0A.
    """
    if len(content) < 16 or any(not 0 <= b <= 0x0A for b in content[7:16]):
        return None
    digits = "".join(str(b % 10) for b in content[7:16])
    qualifier, code = int(digits[0]), int(digits[1:4])
    if qualifier not in (1, 3):
        return None

    new = qualifier == 1
    if code == STAY_CODE and not new:
        event_type = "armed_stay"
    elif code in ARM_CODES:
        # Contact ID: "new event" is opening (disarm), "restore" is closing (arm)
        event_type = "disarmed" if new else "armed"
    elif code in ALARM_CODES:
        event_type = "alarm" if new else "alarm_restored"
    else:
        event_type = "other" if new else "other_restored"

    description = (
        ALARM_CODES.get(code)
        or ARM_CODES.get(code)
        or OTHER_CODES.get(code)
        or f"Contact ID {code}"
    )
    return PanelEvent(
        event_type, code, qualifier, int(digits[4:6]), int(digits[6:9]), description
    )


def _bits(data: bytes, size: int) -> list[bool]:
    """Expand an LSB-first bitmap."""
    return [
        bool(data[i // 8] & (1 << (i % 8))) if i // 8 < len(data) else False
        for i in range(size)
    ]


def _bits_1_8_11_18(data: bytes) -> list[bool]:
    """Expand a bitmap whose first byte is zones 1-8 and second is zones 11-18."""
    return _bits(data[:1], 8) + [False, False] + _bits(data[1:2], 8)


def is_partial_status(content: bytes) -> bool:
    """Return True if this 0xE9 content is a partial status of a known model."""
    return len(content) >= PARTIAL_STATUS_SIZE and content[18] in PARTIAL_MODEL_NAMES


def parse_partial_status(content: bytes) -> dict[str, Any]:
    """Parse the reply to 0x5A, the status command of the AMT 2018 family."""
    if len(content) < PARTIAL_STATUS_SIZE:
        raise AMTProtocolError(f"Status too short: {len(content)} bytes")

    model_id = content[18]
    zones_open = _bits(content[0:6], MAX_ZONES_PROXY)
    zones_violated = _bits(content[6:12], MAX_ZONES_PROXY)
    zones_bypassed = _bits(content[12:18], MAX_ZONES_PROXY)

    state = content[22]
    armed = bool(state & 0x08)
    triggered = bool(state & 0x04)
    siren = bool(state & 0x02) or bool(content[37] & 0x04)
    power = content[28]
    wiring = content[32]

    if content[20] == 0x01:
        armed_a, armed_b = bool(content[21] & 0x01), bool(content[21] & 0x02)
        partitions = {
            "A": {"armed": armed_a, "stay": False, "triggered": armed_a and triggered},
            "B": {"armed": armed_b, "stay": False, "triggered": armed_b and triggered},
        }
        armed = armed or armed_a or armed_b
    else:
        partitions = {}

    pgms = [bool(content[37] & 0x40), bool(content[37] & 0x20)]

    return {
        DATA_CONNECTED: True,
        DATA_MODEL_ID: model_id,
        DATA_MODEL_NAME: PARTIAL_MODEL_NAMES.get(model_id, f"AMT (0x{model_id:02x})"),
        DATA_MAX_ZONES: MAX_ZONES_PROXY,
        DATA_FIRMWARE: f"{content[19] >> 4}.{content[19] & 0x0F}",
        DATA_ZONES_OPEN: zones_open,
        DATA_ZONES_VIOLATED: zones_violated,
        DATA_ZONES_BYPASSED: zones_bypassed,
        DATA_ZONES_TAMPER: _bits_1_8_11_18(content[33:35])[:MAX_ZONES_TAMPER],
        DATA_ZONES_SHORT_CIRCUIT: _bits_1_8_11_18(content[35:37])[
            :MAX_ZONES_SHORT_CIRCUIT
        ],
        DATA_ZONES_LOW_BATTERY: _bits(content[38:43], MAX_ZONES_LOW_BATTERY),
        DATA_ZONES_OPEN_COUNT: sum(zones_open),
        DATA_ZONES_VIOLATED_COUNT: sum(zones_violated),
        DATA_ZONES_BYPASSED_COUNT: sum(zones_bypassed),
        DATA_PARTITIONS: partitions,
        DATA_ARMED: armed,
        DATA_STAY: False,
        DATA_TRIGGERED: triggered,
        # The siren bit alone is not an alarm: arming also beeps the siren.
        DATA_ALARM_ACTIVE: triggered and (armed or siren),
        DATA_AC_POWER: not power & 0x01,
        DATA_BATTERY_CONNECTED: not power & 0x04,
        # This panel reports coarse levels whose encoding is not confirmed.
        DATA_BATTERY_LEVEL: None,
        DATA_SIREN: siren,
        DATA_PGMS: pgms,
        DATA_PROBLEM: bool(state & 0x11) or bool(power & 0x1F) or bool(wiring & 0x0F),
        DATA_BATTERY_LOW: bool(power & 0x02),
        DATA_BATTERY_ABSENT: bool(power & 0x04),
        DATA_BATTERY_SHORT: bool(power & 0x08),
        DATA_AUX_OVERLOAD: bool(power & 0x10),
        DATA_SIREN_WIRE_CUT: bool(wiring & 0x01),
        DATA_SIREN_SHORT: bool(wiring & 0x02),
        DATA_PHONE_LINE_CUT: bool(wiring & 0x04),
        DATA_COMM_FAILURE: bool(wiring & 0x08),
    }


class FrameSplitter:
    """Split a byte stream into frames without ever dropping a byte."""

    def __init__(self) -> None:
        """Initialize the splitter."""
        self.buffer = bytearray()
        self.raw = False

    def feed(self, data: bytes) -> list[bytes]:
        """Return complete frames; after a framing error, return data as is."""
        self.buffer.extend(data)
        frames: list[bytes] = []
        while self.buffer and not self.raw:
            size = self.buffer[0]
            if size in (FRAME_HEARTBEAT, FRAME_ACK):
                frames.append(bytes([self.buffer.pop(0)]))
                continue
            total = size + 2
            if size == 0:
                self.raw = True
            elif len(self.buffer) < total:
                break
            else:
                frame = bytes(self.buffer[:total])
                checksum = 0xFF
                for byte in frame:
                    checksum ^= byte
                if checksum:
                    self.raw = True
                else:
                    del self.buffer[:total]
                    frames.append(frame)
        if self.raw and self.buffer:
            frames.append(self.flush())
        return frames

    def flush(self) -> bytes:
        """Return and clear whatever is buffered."""
        data = bytes(self.buffer)
        self.buffer.clear()
        return data


class ProxySession:
    """One connection from the panel, paired with one to the original server."""

    def __init__(
        self,
        proxy: AMTProxy,
        panel_reader: asyncio.StreamReader,
        panel_writer: asyncio.StreamWriter,
        server_reader: asyncio.StreamReader,
        server_writer: asyncio.StreamWriter,
    ) -> None:
        """Initialize the session."""
        self._proxy = proxy
        self._panel_reader = panel_reader
        self._panel_writer = panel_writer
        self._server_reader = server_reader
        self._server_writer = server_writer
        self._from_panel = FrameSplitter()
        self._from_server = FrameSplitter()
        self._own_lock = asyncio.Lock()
        self._own_reply: asyncio.Future[bytes] | None = None
        self._discard_late_status = False
        self._held: deque[bytes] = deque()
        self._server_busy_since: float | None = None
        self._identified_at: float | None = None

    @property
    def identified(self) -> bool:
        """Return True once the peer identified itself as a panel."""
        return self._identified_at is not None

    @property
    def _raw(self) -> bool:
        return self._from_panel.raw or self._from_server.raw

    async def run(self) -> None:
        """Relay until either side closes."""
        tasks = [
            asyncio.create_task(self._pump(self._panel_reader, True)),
            asyncio.create_task(self._pump(self._server_reader, False)),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._own_reply and not self._own_reply.done():
                self._own_reply.set_exception(AMTConnectionError("Panel disconnected"))
            self.close()

    def close(self) -> None:
        """Close both sides."""
        self._panel_writer.close()
        self._server_writer.close()

    async def _pump(self, reader: asyncio.StreamReader, from_panel: bool) -> None:
        splitter = self._from_panel if from_panel else self._from_server
        handle = self._on_panel_frame if from_panel else self._on_server_frame
        writer = self._server_writer if from_panel else self._panel_writer
        while True:
            timeout = PARTIAL_FRAME_TIMEOUT if splitter.buffer else IDLE_TIMEOUT
            try:
                data = await asyncio.wait_for(reader.read(4096), timeout)
            except TimeoutError:
                if not splitter.buffer:
                    if not from_panel:
                        continue  # only the panel is expected to send heartbeats
                    _LOGGER.info("Panel silent for %ss, closing", IDLE_TIMEOUT)
                    return
                splitter.raw = True
                writer.write(splitter.flush())
                self._enter_raw_mode()
                await writer.drain()
                continue
            if not data:
                _LOGGER.info(
                    "Connection closed by the %s", "panel" if from_panel else "server"
                )
                return
            was_raw = splitter.raw
            for frame in splitter.feed(data):
                handle(frame)
            if splitter.raw and not was_raw:
                self._enter_raw_mode()
            await writer.drain()

    def _enter_raw_mode(self) -> None:
        _LOGGER.warning(
            "Unrecognised traffic: relaying bytes only, without reading the state,"
            " until the panel reconnects"
        )
        self._release_held()

    def _on_panel_frame(self, frame: bytes) -> None:
        if self._raw or len(frame) < 3:
            self._server_writer.write(frame)
            return

        command, content = frame[1], frame[2:-1]
        _LOGGER.debug(
            "Panel: cmd=0x%02X len=%d %s",
            command,
            len(content),
            content.hex(" ") if command in LOGGABLE_COMMANDS else "",
        )

        if command == FRAME_START:
            if self._own_reply and not self._own_reply.done():
                self._own_reply.set_result(content)
                self._discard_late_status = False
                return
            if (
                self._discard_late_status
                and self._server_busy_since is None
                and is_partial_status(content)
            ):
                self._discard_late_status = False
                return

        self._server_writer.write(frame)

        if command == CMD_CONNECTION_INFO:
            if self._identified_at is None:
                self._identified_at = asyncio.get_running_loop().time()
                self._proxy.panel_identified(self)
        elif command in EVENT_COMMANDS:
            event = parse_event(content)
            if event:
                self._proxy.handle_event(event)
            else:
                _LOGGER.debug("Event not understood")
        elif command not in PANEL_INITIATED:
            self._server_busy_since = None
            if command == FRAME_START and is_partial_status(content):
                self._proxy.handle_status(parse_partial_status(content))

    def _on_server_frame(self, frame: bytes) -> None:
        # ACKs and clock replies answer the panel, so they are never delayed
        if self._raw or len(frame) < 3 or frame[1] == CMD_DATETIME:
            self._panel_writer.write(frame)
            return

        # Commands may contain the user password: do not log their content
        _LOGGER.debug("Server: cmd=0x%02X len=%d", frame[1], len(frame) - 3)
        if self._own_reply or self._held:
            self._held.append(frame)
            return
        self._forward_server_command(frame)

    def _forward_server_command(self, frame: bytes) -> None:
        self._server_busy_since = asyncio.get_running_loop().time()
        self._panel_writer.write(frame)

    def _release_held(self) -> None:
        while self._held:
            self._forward_server_command(self._held.popleft())

    def _can_send(self) -> bool:
        now = asyncio.get_running_loop().time()
        if self._raw or self._from_server.buffer or self._from_panel.buffer:
            return False
        if self._identified_at is None or now - self._identified_at < SETTLE_TIME:
            return False
        return (
            self._server_busy_since is None
            or now - self._server_busy_since > SERVER_COMMAND_TIMEOUT
        )

    async def request(self, frame: bytes, wait: float = 0) -> bytes | None:
        """Send our own command between the server's and return the reply content.

        Returns None if the line did not become free within `wait` seconds.
        """
        async with self._own_lock:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + wait
            while not self._can_send():
                if loop.time() >= deadline:
                    return None
                await asyncio.sleep(0.1)

            self._server_busy_since = None
            self._own_reply = loop.create_future()
            try:
                self._panel_writer.write(frame)
                return await asyncio.wait_for(self._own_reply, COMMAND_TIMEOUT)
            except TimeoutError as err:
                self._discard_late_status = True
                raise AMTConnectionError("Response timeout") from err
            finally:
                self._own_reply = None
                self._release_held()


class AMTProxy(AMTServer):
    """Proxy with the same interface as AMTServer."""

    def __init__(
        self,
        port: int,
        password: str,
        upstream_host: str,
        upstream_port: int,
        panel_ip: str | None = None,
        polling: bool = True,
    ) -> None:
        """Initialize the proxy."""
        super().__init__(port=port, password=password)
        self._upstream_host = upstream_host
        self._upstream_port = upstream_port
        self._panel_ip = panel_ip or None
        self._polling = polling
        self._password_rejected = False
        self._poll_failures = 0
        self._session: ProxySession | None = None
        self._tasks: set[asyncio.Task] = set()
        self._status: dict[str, Any] = self._unknown_status()
        self._stay: dict[str, bool] = {}
        self._alarm_since: float | None = None
        self._update_callback: Callable[[dict[str, Any], bool], None] | None = None
        self._event_callback: Callable[[PanelEvent], None] | None = None

    @staticmethod
    def _unknown_status() -> dict[str, Any]:
        return {
            DATA_CONNECTED: False,
            DATA_MAX_ZONES: MAX_ZONES_PROXY,
            DATA_ARMED: None,
        }

    @property
    def initial_status(self) -> dict[str, Any]:
        """Return the state before anything was received."""
        return self._unknown_status()

    def set_callbacks(
        self,
        on_update: Callable[[dict[str, Any], bool], None],
        on_event: Callable[[PanelEvent], None],
    ) -> None:
        """Set callbacks: on_update(status, refresh_wanted) and on_event(event)."""
        self._update_callback = on_update
        self._event_callback = on_event

    @property
    def connected(self) -> bool:
        """Return True if an identified panel is connected."""
        return self._session is not None

    async def stop(self) -> None:
        """Stop listening and close the connections."""
        self._running = False
        if self._server:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._session = None
        self._server = None
        _LOGGER.info("AMT proxy stopped")

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Pair an incoming connection with one to the original server."""
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        session: ProxySession | None = None
        try:
            peer = writer.get_extra_info("peername")[0]
            if self._panel_ip and peer != self._panel_ip:
                _LOGGER.warning("Refused connection from %s: not the panel", peer)
                return
            try:
                server_reader, server_writer = await asyncio.wait_for(
                    asyncio.open_connection(self._upstream_host, self._upstream_port),
                    UPSTREAM_CONNECT_TIMEOUT,
                )
            except (OSError, TimeoutError) as err:
                # Do not answer in the server's place: the panel would consider
                # delivered an event the server never got. It retries by itself.
                _LOGGER.warning(
                    "Cannot reach %s:%s (%s); dropping the panel so it retries",
                    self._upstream_host,
                    self._upstream_port,
                    err or type(err).__name__,
                )
                return
            upstream_ip, upstream_port = server_writer.get_extra_info("peername")[:2]
            local_ip = server_writer.get_extra_info("sockname")[0]
            if upstream_ip == local_ip and upstream_port == self._port:
                _LOGGER.error(
                    "%s resolves to Home Assistant itself. Use the server's IP"
                    " address, or exclude Home Assistant from the DNS/NAT redirect",
                    self._upstream_host,
                )
                server_writer.close()
                return
            _LOGGER.info("Relaying %s to %s", peer, self._upstream_host)
            session = ProxySession(self, reader, writer, server_reader, server_writer)
            await session.run()
        except OSError as err:
            _LOGGER.info("Connection lost: %s", err)
        finally:
            writer.close()
            self._tasks.discard(task)
            if session is not None and self._session is session:
                self._session = None
                self._status = {**self._status, DATA_CONNECTED: False}
                self._notify(False)

    def panel_identified(self, session: ProxySession) -> None:
        """Make this the active session."""
        old, self._session = self._session, session
        if old:
            _LOGGER.info("Panel reconnected, closing the previous connection")
            old.close()
        _LOGGER.info("Panel identified")
        if not self._password_rejected:
            self._poll_failures = 0
        self._status = {**self._status, DATA_CONNECTED: True}
        self._notify(False)

    def handle_event(self, event: PanelEvent) -> None:
        """Update the state from a Contact ID event."""
        _LOGGER.debug("Event: %s", event)
        status = dict(self._status)
        part = {1: "A", 2: "B"}.get(event.partition)
        parts = {k: dict(v) for k, v in status.get(DATA_PARTITIONS, {}).items()}

        if event.type in ("armed", "armed_stay", "disarmed"):
            armed, stay = event.type != "disarmed", event.type == "armed_stay"
            if part in parts:
                parts[part]["armed"] = armed
                self._stay[part] = stay
            else:
                for values in parts.values():
                    values["armed"] = armed
                self._stay = {name: stay for name in ("A", "B", "")}
            status[DATA_PARTITIONS] = parts
            status[DATA_ARMED] = (
                any(p["armed"] for p in parts.values()) if parts else armed
            )
            if not status[DATA_ARMED]:
                self._alarm_since = None
                status[DATA_TRIGGERED] = status[DATA_ALARM_ACTIVE] = False
                for values in parts.values():
                    values["triggered"] = False
        elif event.type == "alarm":
            self._alarm_since = asyncio.get_running_loop().time()
            status[DATA_ALARM_ACTIVE] = True
            if (
                event.code in ZONE_ALARM_CODES
                and 1 <= event.zone_user <= MAX_ZONES_PROXY
            ):
                violated = list(
                    status.get(DATA_ZONES_VIOLATED) or [False] * MAX_ZONES_PROXY
                )
                violated[event.zone_user - 1] = True
                status[DATA_ZONES_VIOLATED] = violated
                status[DATA_ZONES_VIOLATED_COUNT] = sum(violated)

        self._status = self._with_stay(status)
        self._notify(True)
        if self._event_callback:
            self._event_callback(event)

    def handle_status(self, status: dict[str, Any], notify: bool = True) -> None:
        """Take over a full status."""
        if self._status.get(DATA_ARMED) and not status[DATA_ARMED]:
            self._alarm_since = None
        if self._alarm_since is not None:
            # A silent alarm may not show in the status: keep it for a while
            if asyncio.get_running_loop().time() - self._alarm_since < ALARM_LATCH_TIME:
                status[DATA_ALARM_ACTIVE] = True
            else:
                self._alarm_since = None
        if not status[DATA_ARMED]:
            self._stay = {}
        for name, values in status[DATA_PARTITIONS].items():
            if not values["armed"]:
                self._stay.pop(name, None)
        status[DATA_CONNECTED] = self.connected
        self._status = self._with_stay(status)
        if notify:
            self._notify(False)

    def _with_stay(self, status: dict[str, Any]) -> dict[str, Any]:
        """Add stay mode, which only the events tell."""
        parts = {
            name: {**values, "stay": values["armed"] and self._stay.get(name, False)}
            for name, values in status.get(DATA_PARTITIONS, {}).items()
        }
        return {
            **status,
            DATA_PARTITIONS: parts,
            DATA_STAY: bool(status.get(DATA_ARMED)) and self._stay.get("", False),
        }

    def _notify(self, refresh_wanted: bool) -> None:
        if self._update_callback:
            self._update_callback(self._status, refresh_wanted and self._polling)

    async def get_status(self) -> dict[str, Any]:
        """Return the state, asking the panel if polling is on and the line free.

        A failed request does not make the state unavailable: the relay and the
        events do not depend on it.
        """
        if self._session and self._polling and self._poll_failures < MAX_POLL_FAILURES:
            try:
                await self._poll(self._session)
            except AMTServerError as err:
                self._poll_failures += 1
                if isinstance(err, AMTNackError) and err.nack_code == NACK_WRONG_PASSWORD:
                    # Do not insist: repeated attempts may lock the panel
                    self._poll_failures = MAX_POLL_FAILURES
                    self._password_rejected = True
                _LOGGER.warning("Status request failed: %s", err)
                if self._poll_failures >= MAX_POLL_FAILURES:
                    _LOGGER.error(
                        "Status requests are off until %s; events still work",
                        "the integration is reloaded with the right password"
                        if self._password_rejected
                        else "the panel reconnects",
                    )
        return self._status

    async def _poll(self, session: ProxySession) -> None:
        content = await session.request(self._build_frame(CMD_STATUS_PARTIAL))
        if content is None:
            return  # the server is using the line; next time
        self._check_nack(content)
        if not is_partial_status(content):
            raise AMTProtocolError(
                f"unexpected reply ({len(content)} bytes): {content.hex(' ')}"
            )
        self._poll_failures = 0
        self.handle_status(parse_partial_status(content), notify=False)

    def _check_nack(self, content: bytes) -> None:
        if len(content) != 1 or not 0xE0 <= content[0] <= 0xEF:
            return
        raise AMTNackError(content[0])

    async def _send_command(self, command: bytes, password: str | None = None) -> bytes:
        """Send a command and return the reply as a frame, like AMTServer."""
        if not self._session:
            raise AMTConnectionError("No panel connected")
        content = await self._session.request(
            self._build_frame(command, password), wait=SERVER_COMMAND_TIMEOUT
        )
        if content is None:
            raise AMTConnectionError("Panel busy with the original server")
        self._check_nack(content)
        body = bytes([len(content) + 1, FRAME_START]) + content
        return body + bytes([self._calculate_checksum(body)])
