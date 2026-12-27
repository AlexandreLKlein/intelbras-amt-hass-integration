"""Tests of the proxy mode."""

import asyncio

from conftest import Peer, event, frame, status
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.intelbras_amt import proxy as proxy_module
from custom_components.intelbras_amt.proxy import (
    FrameSplitter,
    parse_event,
    parse_partial_status,
)

HELLO = frame(0x94, bytes.fromhex("45 12 34 30 00 01"))
POLL = bytes.fromhex("08 E9 21 31 32 33 34 5A 21 40")
ACK = b"\xfe"
CENTRAL = "alarm_control_panel.amt_porta_{}_central"


@pytest.fixture
async def setup(hass, unused_tcp_port_factory, monkeypatch):
    """Return a function that starts everything and connects the panel."""
    monkeypatch.setattr(proxy_module, "SETTLE_TIME", 0)
    monkeypatch.setattr(proxy_module, "COMMAND_TIMEOUT", 0.3)
    cloud, panel, tasks = Peer(), Peer(), []
    cloud_port, port = unused_tcp_port_factory(), unused_tcp_port_factory()
    server = await asyncio.start_server(cloud.handle, "127.0.0.1", cloud_port)

    async def start(scan_interval=300, hello=True, **extra):
        entry = MockConfigEntry(
            domain="intelbras_amt",
            data={
                "mode": "proxy",
                "port": port,
                "password": "1234",
                "upstream_host": "127.0.0.1",
                "upstream_port": cloud_port,
                "scan_interval": scan_interval,
                **extra,
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        panel.writer = writer
        tasks.append(asyncio.create_task(panel.handle(reader, writer)))
        if hello:
            panel.send(HELLO)
            await cloud.wait_for(HELLO)
            cloud.send(ACK)
            await panel.wait_for(ACK)
        coordinator = hass.data["intelbras_amt"][entry.entry_id]["coordinator"]
        return entry, coordinator, port

    yield start, panel, cloud
    for entry in hass.config_entries.async_entries("intelbras_amt"):
        if entry.state.recoverable:
            await hass.config_entries.async_unload(entry.entry_id)
    for task in tasks:
        await asyncio.wait_for(task, 3)
    server.close()


async def settle(hass):
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()


def test_splitter_never_loses_bytes():
    stream = HELLO + b"\xf7" + frame(0xB0, event(1, 130, 1, 3)) + ACK
    splitter = FrameSplitter()
    frames = [f for b in stream for f in splitter.feed(bytes([b]))]
    assert len(frames) == 4 and b"".join(frames) == stream
    splitter = FrameSplitter()
    garbage = b"\x05\x01\x02\x03\x04\x05\x06rest"
    assert b"".join(splitter.feed(garbage)) == garbage and splitter.raw


def test_parsers():
    ev = parse_event(event(1, 130, 1, 12))
    assert (ev.type, ev.partition, ev.zone_user) == ("alarm", 1, 12)
    assert parse_event(event(3, 401, 0, 1)).type == "armed"
    assert parse_event(event(1, 401, 0, 1)).type == "disarmed"
    assert parse_event(event(3, 456, 0, 1)).type == "armed_stay"
    st = parse_partial_status(status(b0=0b101, b22=0x08, b21=0x01, b28=0x01))
    assert st["zones_open"][:4] == [True, False, True, False]
    assert st["armed"] and st["partitions"]["A"]["armed"]
    assert not st["partitions"]["B"]["armed"] and not st["ac_power"]
    # Beeps while arming are not an alarm
    assert not parse_partial_status(status(b22=0x0A))["alarm_active"]


async def test_relay_and_events(hass, setup):
    start, panel, cloud = setup
    _, _, port = await start(scan_interval=0)
    fired = async_capture_events(hass, "intelbras_amt_event")
    entity = CENTRAL.format(port)
    assert hass.states.get(entity).state == "unknown"

    for data, state in (
        (event(3, 401, 0, 1), "armed_away"),
        (event(1, 130, 1, 3), "triggered"),
        (event(1, 401, 0, 1), "disarmed"),
        (event(3, 456, 0, 1), "armed_home"),
    ):
        panel.send(frame(0xB0, data))
        await cloud.wait_for(frame(0xB0, data))
        await settle(hass)
        assert hass.states.get(entity).state == state
    assert [e.data["type"] for e in fired] == [
        "armed", "alarm", "disarmed", "armed_stay",
    ]
    assert fired[1].data["zone_user"] == 3
    state = hass.states.get(f"event.amt_porta_{port}_evento")
    assert state.attributes["event_type"] == "armed_stay"
    # The proxy itself never spoke
    assert panel.received == ACK


async def test_passive_reads_status_asked_by_app(hass, setup):
    start, panel, cloud = setup
    _, _, port = await start(scan_interval=0)
    cloud.send(POLL)
    await panel.wait_for(POLL)
    reply = frame(0xE9, status(b0=0b10))
    panel.send(reply)
    await cloud.wait_for(reply)
    await settle(hass)
    assert hass.states.get(f"binary_sensor.amt_porta_{port}_zona_2").state == "on"
    assert hass.states.get(CENTRAL.format(port)).state == "disarmed"


async def test_own_poll_is_hidden_and_server_command_waits(hass, setup):
    start, panel, cloud = setup
    _, coordinator, port = await start()
    before = cloud.received
    refresh = asyncio.create_task(coordinator.async_refresh())
    await panel.wait_for(POLL)

    # The server sends a command, and an event gets its ACK, during our request
    command = frame(0xE9, b"\x211234A\x21")
    cloud.send(ACK + command)
    await asyncio.sleep(0.05)
    assert panel.received.endswith(POLL + ACK)
    panel.send(frame(0xE9, status(b22=0x08, b21=0x03)))
    await refresh
    await panel.wait_for(command)
    assert hass.states.get(CENTRAL.format(port)).state == "armed_away"
    assert cloud.received == before

    # While the server awaits its reply we stay quiet
    count = panel.received.count(POLL)
    await coordinator.async_refresh()
    assert panel.received.count(POLL) == count
    panel.send(frame(0xE9, ACK))
    await cloud.wait_for(frame(0xE9, ACK))


async def test_poll_failures(hass, setup):
    start, panel, cloud = setup
    _, coordinator, port = await start()
    before = cloud.received
    await coordinator.async_refresh()  # times out
    panel.send(frame(0xE9, status()))  # late reply is not relayed
    await settle(hass)
    assert cloud.received == before
    for _ in range(4):
        await coordinator.async_refresh()
    assert panel.received.count(POLL) == 3
    assert coordinator.server.connected
    panel.send(frame(0xB0, event(3, 401, 0, 1)))
    await settle(hass)
    assert hass.states.get(CENTRAL.format(port)).state == "armed_away"


async def test_wrong_password_is_not_retried(hass, setup):
    start, panel, _ = setup
    _, coordinator, _ = await start()
    panel.on_data = lambda d: POLL in d and panel.send(frame(0xE9, b"\xe1"))
    for _ in range(3):
        await coordinator.async_refresh()
    assert panel.received.count(POLL) == 1


async def test_unknown_traffic_is_still_relayed(hass, setup):
    start, panel, cloud = setup
    await start()
    garbage = b"\x05\x01\x02\x03\x04\x05\x06\x07"
    panel.send(garbage)
    await cloud.wait_for(garbage)
    cloud.send(b"\x05hello world")
    await panel.wait_for(b"\x05hello world")


async def test_disconnect_and_unload(hass, setup):
    start, panel, cloud = setup
    entry, _, port = await start()
    await settle(hass)
    cloud.writer.close()
    await settle(hass)
    assert hass.states.get(CENTRAL.format(port)).state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_other_ip_refused(hass, setup):
    start, panel, cloud = setup
    await start(hello=False, panel_ip="10.0.0.9")
    await settle(hass)
    assert cloud.writer is None


async def test_loop_to_itself_is_refused(hass, setup, unused_tcp_port, caplog):
    entry = MockConfigEntry(
        domain="intelbras_amt",
        data={
            "mode": "proxy", "port": unused_tcp_port, "password": "1234",
            "upstream_host": "127.0.0.1", "upstream_port": unused_tcp_port,
            "scan_interval": 0,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    reader, writer = await asyncio.open_connection("127.0.0.1", unused_tcp_port)
    assert await asyncio.wait_for(reader.read(), 3) == b""
    writer.close()
    assert "resolves to Home Assistant itself" in caplog.text


async def test_config_flow(hass, setup, unused_tcp_port):
    flow = hass.config_entries.flow
    result = await flow.async_init("intelbras_amt", context={"source": "user"})
    result = await flow.async_configure(
        result["flow_id"], {"next_step_id": "proxy"}
    )
    data = {
        "port": unused_tcp_port,
        "password": "1234",
        "upstream_host": "amt.intelbras.com.br",
        "upstream_port": 9009,
        "panel_ip": "x",
        "scan_interval": 10,
    }
    result = await flow.async_configure(result["flow_id"], data)
    assert result["errors"] == {"panel_ip": "invalid_ip"}
    result = await flow.async_configure(
        result["flow_id"], {**data, "panel_ip": "192.168.0.50"}
    )
    assert result["type"] == "create_entry" and result["data"]["mode"] == "proxy"
    await hass.async_block_till_done()
    options = await hass.config_entries.options.async_init(result["result"].entry_id)
    done = await hass.config_entries.options.async_configure(
        options["flow_id"], {"scan_interval": 0}
    )
    assert done["type"] == "create_entry"
    await hass.async_block_till_done()


async def test_server_mode_still_loads(hass, setup, unused_tcp_port, monkeypatch):
    entry = MockConfigEntry(
        domain="intelbras_amt", data={"port": unused_tcp_port, "password": "1234"}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(f"switch.amt_porta_{unused_tcp_port}_pgm_19")
    assert not hass.states.async_entity_ids("event")
