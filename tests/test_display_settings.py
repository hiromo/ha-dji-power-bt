"""Timeout controls and preservation of the station temperature unit."""
import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import test_manager_v070 as base
from test_app_initialization import entity_platforms
from test_ble_reliability import tlv

p = base.load("protocol_config")
header = p.build_keyed_header(timestamp_ms=1)
initial = bytes.fromhex("00000000 3c000000 08070000 01")
ack = bytes.fromhex("0e100400 00000000 0c100400 00000000")


def report(raw, cmd=0x62):
    prefix = bytes(4) if cmd == 0x60 else b""
    return p.parse_power_config(prefix + header + tlv(0x100C, raw), source_cmd_id=cmd)


def ready(model=0x94):
    item = base.make_manager()
    item.model_code = model
    item.capabilities = base.load("capabilities").capabilities_for_model_code(model)
    item.state.connected = item.state.authenticated = True
    item.state.connection_phase = "ready"
    item._apply_config(report(initial), source="0x62")
    item._request = AsyncMock(return_value=SimpleNamespace(payload=header + ack, seq=1))
    return item


def test_auro_wire_bytes_and_field_preservation():
    payload, updated = p.build_display_setting_payload(
        initial, "screen_timeout", "30_min", timestamp_ms=0x1a2d5c1a971
    )
    assert payload == bytes.fromhex(
        "00001000 71a9c1d5a2010000 00000000 0c100d00 00000000 08070000 08070000 01 "
        "0e100e00 0c00 316630306566666666663766"
    )
    assert updated == payload[20:33]
    with pytest.raises(ValueError):
        p.build_display_setting_payload(initial, "temperature_unit", "fahrenheit")
    with pytest.raises(ValueError):
        p.build_display_setting_payload(initial[:-1], "screen_timeout", "10_s")


@pytest.mark.parametrize("unit", [0, 1, 2, 255])
def test_timeout_writes_preserve_unit(unit):
    raw = bytes.fromhex("78563412 00000000 08070000") + bytes([unit])
    assert report(raw).display_option("device_timeout") is None
    assert report(raw).display_option("screen_timeout") == "never"
    for field, (index, options) in p.DISPLAY_SETTINGS.items():
        for option, number in options.items():
            _, value = p.build_display_setting_payload(raw, field, option)
            expected = bytearray(raw)
            expected[index * 4:index * 4 + 4] = number.to_bytes(4, "little")
            assert value == expected
            assert value[12] == unit
            assert report(value, 0x60).display_option(field) == option


def test_ambiguous_and_nested_records_are_not_writable():
    record = tlv(0x100C, initial)
    for body in (record[:-1], record * 2, record + b"\x0c", tlv(0x1001, record),
                 tlv(0x100C, initial[:-1]), tlv(0x100C, initial + b"\0")):
        cfg = p.parse_power_config(header + body, source_cmd_id=0x62)
        assert 0x100C not in cfg.setting_records


@pytest.mark.parametrize("model", [0x94, 0x98, 0x9E, 0x91, 0x97, None])
def test_selects(entity_platforms, model):
    async def scenario():
        m = ready(model)
        entities = []
        await entity_platforms[2].async_setup_entry(
            m.hass, SimpleNamespace(runtime_data=m), entities.extend
        )
        assert all(e._key != "temperature_unit" for e in entities)
        with pytest.raises(base.HomeAssistantError):
            await m.async_set_display_setting("temperature_unit", "fahrenheit")
        m._request.assert_not_called()
        controls = {e._key: e for e in entities if e._key in p.DISPLAY_SETTINGS}
        if model not in (0x94, 0x98, 0x9E):
            assert not controls
            with pytest.raises(base.HomeAssistantError):
                await m.async_set_display_setting("device_timeout", "1_h")
            m._request.assert_not_called()
            return
        assert {k: e.current_option for k, e in controls.items()} == {
            "device_timeout": "never", "screen_timeout": "1_min",
            "ac_output_timeout": "30_min",
        }
        for path in ("strings.json", "translations/en.json"):
            labels = json.loads((base.ROOT / path).read_text(encoding="utf-8"))["entity"]["select"]
            for key, e in controls.items():
                assert e.available and e._attr_unique_id.endswith("_" + key)
                assert list(labels[e._attr_translation_key]["state"]) == e.options
        screen = controls["screen_timeout"]
        screen.async_write_ha_state = Mock()
        m._apply_config(report(initial[:-1] + b"\0"), source="0x62")
        assert screen.available and screen.current_option == "1_min"
        with pytest.raises(base.HomeAssistantError):
            await screen.async_select_option("auto")
        await screen.async_select_option("10_s")
        screen.async_write_ha_state.assert_called_once()
        assert screen.current_option == "10_s"
        m._apply_config(report(bytes.fromhex("00000000 0a000000 08070000 00")), source="0x62")
        assert m.state.reflection_confirmed
        m._apply_config(report(b""), source="0x62")
        assert all(not e.available and e.current_option is None for e in controls.values())
        m._read_current_config = AsyncMock(return_value=report(b""))
        with pytest.raises(base.HomeAssistantError):
            await m.async_set_display_setting("screen_timeout", "10_s")
        m._request.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("result", [
    ack[:8], ack[8:], tlv(0x100C, b"\1\0\0\0") + ack[:8],
    ack[8:] + tlv(0x100E, b"\1\0\0\0"),
])
def test_both_key_results_required(result):
    async def scenario():
        m = ready()
        m._request.return_value.payload = header + result
        with pytest.raises(base.HomeAssistantError):
            await m.async_set_display_setting("device_timeout", "12_h")
        assert m.state.config.setting_records[0x100C] == initial
        assert not m._pending_verifications and m._last_config_report_monotonic is None

    asyncio.run(scenario())


def test_intervening_old_report_refreshes_sibling_before_edit():
    async def scenario():
        m = ready()
        await m.async_set_display_setting("device_timeout", "1_h")
        m._apply_config(report(initial), source="0x62")
        fresh = bytes.fromhex("100e0000 3c000000 08070000 02")
        m._read_current_config = AsyncMock(return_value=report(fresh, 0x60))
        await m.async_set_display_setting("ac_output_timeout", "never")
        m._read_current_config.assert_awaited_once()
        target = fresh[:8] + bytes(4) + b"\2"
        assert m._request.await_args.kwargs["payload"][20:33] == target
        m._apply_config(report(target), source="0x62")
        assert m.state.reflection_confirmed

    asyncio.run(scenario())


def test_shared_write_revision_and_readback():
    async def scenario():
        m = ready()
        await m.async_set_display_setting("screen_timeout", "10_s")
        await m.async_set_display_setting("screen_timeout", "10_s")
        m._request.assert_awaited_once()
        await m.async_set_display_setting("device_timeout", "1_h")
        target = bytes.fromhex("100e0000 0a000000 08070000 01")
        assert m._request.await_args.kwargs["payload"][20:33] == target
        assert m.write_history[0]["verification_source"] == "superseded_by_new_write"
        m._apply_config(report(target[:-1] + b"\2"), source="0x62")
        pending, = m._pending_verifications.values()
        pending.policy = replace(pending.policy, wait_for_report_s=0)
        m._read_current_config = AsyncMock(return_value=report(target, 0x60))
        await m._verification_tasks[pending.key]
        assert m.state.reflection_confirmed and m.state.verification_readback_count == 1

    asyncio.run(scenario())
