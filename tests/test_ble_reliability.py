"""Behavior regressions from the September 2026 long-session audit."""
from __future__ import annotations

import asyncio
import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import test_manager_v070 as base

protocol = base.load("protocol")


def tlv(key: int, value: bytes) -> bytes:
    return key.to_bytes(2, "little") + len(value).to_bytes(2, "little") + value


def config():
    limits = b"".join(n.to_bytes(4, "little") for n in (100, 50, 90, 50, 0, 10))
    output = tlv(0x1014, bytes((2, 1, 2))) + tlv(0x1014, bytes((5, 1, 1)))
    modes = tlv(0x101F, b"\x01" + (500).to_bytes(4, "little") + b"\x01")
    modes += tlv(0x101F, b"\x02" + (1000).to_bytes(4, "little") + b"\x02")
    return protocol.parse_power_config(
        tlv(0x1018, base._scheduled_1018_value()) + tlv(0x1005, limits)
        + tlv(0x100D, output) + tlv(0x101E, modes), source_cmd_id=0x62,
    )


def ready_manager():
    item = base.make_manager()
    item.state.connected = item.state.authenticated = True
    item.state.connection_phase = "ready"
    item._apply_config(config(), source="0x62", notify=False)
    return item


def response(command: int, payload: bytes, seq: int = 1):
    return protocol.parse_duml_frame(protocol.build_duml_frame(
        sender=0xAB, receiver=0x02, seq=seq, cmd_type=0x80,
        cmd_set=0x5A, cmd_id=command, payload=payload,
    ))


@pytest.mark.parametrize("value, expected", [
    (b"\x08\x000c000008", True),
    (b"\x09\x000c000000\x00", False),
    (b"\x08\x000b000008", False),
    (b"\x06\x000c0000", None),
    (b"\x08\x000c0000zz", None),
    (b"\x06\x000c000008", None),
])
def test_sdc_rule_11(value, expected):
    payload = tlv(0x100E, value)
    cfg = protocol.parse_power_config(payload, source_cmd_id=0x62)
    assert protocol.parse_sdc_diagnostics(cfg) == {
        "rule_11": {"source": "0x62", "present": expected}
    }
    for invalid in (payload + b"\xff", tlv(0x1001, payload)):
        cfg = protocol.parse_power_config(invalid, source_cmd_id=0x62)
        assert protocol.parse_sdc_diagnostics(cfg) == {}
    cfg = protocol.parse_power_config(payload, source_cmd_id=0x63)
    assert protocol.parse_sdc_diagnostics(cfg) == {}


@pytest.mark.parametrize("model", [0x91, 0x94, 0x97, 0x98, 0x9E, 0xFF])
def test_station_rules_are_session_scoped_and_diagnostic_only(model):
    async def scenario():
        class Entry(base.FakeEntry):
            data = dict(base.FakeEntry.data, model_code=model)

        item = base.manager_mod.DjiPowerManager(
            base.FakeHass(asyncio.get_running_loop()), Entry(),
            connection_operation_lock=asyncio.Lock(),
        )
        capabilities = item.capabilities

        def snapshot():
            return base.load("manager_diagnostics").manager_runtime_snapshot(item)

        assert snapshot()["station_rules"] is None
        assert snapshot()["station_rules_source"] is None
        header = protocol.build_keyed_header(timestamp_ms=0)
        rules = tlv(0x100E, b"\x0d\x00200021092080\x00")
        cfg = protocol.parse_power_config(bytes(4) + header + rules, source_cmd_id=0x60)
        item._apply_config(cfg, source="0x60_initial", notify=False)
        item._handle_unsolicited_frame(response(0x62, header + tlv(0x1004, b"")))
        data = snapshot()
        assert data["station_rules"] == [0, 5, 8, 11, 21, 31]
        assert data["station_rules_source"] == "0x60"
        if model == 0x94:
            assert data["sdc_diagnostics"]["rule_11"]["present"] is True
        else:
            assert data["sdc_diagnostics"] is None
        item._handle_unsolicited_frame(response(0x62, tlv(0x100E, b"\x06\x000300f8")))
        assert snapshot()["station_rules"] == []
        assert snapshot()["station_rules_source"] == "0x62"
        for invalid in (rules + rules, tlv(0x100E, b"\x06\x001000ff")):
            item._handle_unsolicited_frame(response(0x62, rules))
            item._handle_unsolicited_frame(response(0x62, invalid))
            assert snapshot()["station_rules"] is None
            assert snapshot()["station_rules_source"] == "0x62"
        item._handle_unsolicited_frame(response(0x62, rules))
        item._reset_protocol_state()
        assert snapshot()["station_rules"] is None
        assert snapshot()["station_rules_source"] is None
        assert item.capabilities == capabilities

    asyncio.run(scenario())


def test_station_rule_export_keeps_raw_record_redacted(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "homeassistant.components.diagnostics",
        SimpleNamespace(async_redact_data=lambda data, keys: data),
    )
    diagnostics = base.load("diagnostics")

    async def scenario():
        item = base.make_manager()
        value = b"\x08\x000c000008"
        payload = tlv(0x100E, value)
        frame = protocol.build_duml_frame(
            sender=0xAB, receiver=0x02, seq=1, cmd_type=0x80,
            cmd_set=0x5A, cmd_id=0x62, payload=payload,
        )
        item._on_notify("test", bytearray(frame))
        entry = SimpleNamespace(data={}, runtime_data=item)
        state = (await diagnostics.async_get_config_entry_diagnostics(item.hass, entry))["state"]
        assert state["station_rules"] == [11]
        exported = state["latest_safe_payloads"]["rx_0x62"]["payload_hex"]
        assert bytes.fromhex(exported) == tlv(0x100E, b"*" * len(value))

    asyncio.run(scenario())


def test_power_2000_sdc_diagnostics_follow_device_reports_only():
    async def scenario():
        item = base.make_manager()

        def snapshot():
            return base.load("manager_diagnostics").manager_runtime_snapshot(item)["sdc_diagnostics"]

        empty = {"rule_11": None, "output_table": None}
        assert snapshot() == empty
        header = protocol.build_keyed_header(timestamp_ms=0)
        rules = tlv(0x100E, b"\x08\x000c000008")
        item._handle_unsolicited_frame(response(0x62, header + rules))
        rows = tlv(0x1014, bytes((5, 1, 1))) + tlv(0x1014, bytes((5, 2, 2)))
        payload = bytes(4) + header + tlv(0x100D, rows)
        cfg = protocol.parse_power_config(payload, source_cmd_id=0x60)
        item._apply_config(cfg, source="0x60_initial", notify=False)
        cfg.output_interface_states.clear()
        assert snapshot() == {
            "rule_11": {"source": "0x62", "present": True},
            "output_table": {
                "source": "0x60", "complete": True,
                "sdc1": [{"raw_state": 1, "enabled": True}],
                "sdc2": [{"raw_state": 2, "enabled": False}],
            },
        }
        assert not item.capabilities.has_sdc_control
        row = tlv(0x1014, bytes((5, 1, 9)))
        item._handle_unsolicited_frame(response(0x62, tlv(0x100D, row + row + b"\xff")))
        assert snapshot()["output_table"] == {
            "source": "0x62", "complete": False,
            "sdc1": [{"raw_state": 9, "enabled": None}] * 2, "sdc2": [],
        }
        item._handle_unsolicited_frame(response(0x62, rules + rules))
        assert snapshot()["rule_11"]["present"] is None
        item._reset_protocol_state()
        assert snapshot() == empty

    asyncio.run(scenario())


@pytest.mark.parametrize("method,current,changed,key", [
    ("async_set_off_peak_power", 800, 900, 0x1018),
    ("async_set_charge_limit", 90, 95, 0x1005),
    ("async_set_discharge_limit", 10, 15, 0x1005),
    ("async_set_off_peak_charge_enabled", False, True, 0x1018),
    ("async_set_peak_discharge_enabled", False, True, 0x1018),
    ("async_set_energy_optimization_mode", "scheduled", "disabled", 0x1018),
    ("async_set_ac_output_enabled", False, True, 0x100D),
    ("async_set_sdc_enabled", True, False, 0x100D),
    ("async_set_charging_mode", "slow", "fast", 0x101E),
])
def test_setters_coalesce_duplicates_and_preserve_verification(method, current, changed, key):
    async def scenario():
        item = ready_manager()
        request = AsyncMock(return_value=response(
            0x63, protocol.build_keyed_header(timestamp_ms=1) + tlv(key, bytes(4))
        ))
        item._request = request
        setter = getattr(item, method)
        await setter(current)
        request.assert_not_awaited()
        await setter(changed)
        assert request.await_count == 1
        assert item.state.write_verification_pending
        assert item.state.reflection_confirmed is None
        await setter(changed)
        assert request.await_count == 1
        assert item.state.write_verification_pending  # Coalescing is not confirmation.
        pending = next(iter(item._pending_verifications.values()))
        task = item._verification_tasks[pending.key]
        item._finish_write_verification(pending, confirmed=None, source="test_expired")
        task.cancel()
        await setter(changed)  # An expired optimistic value cannot suppress retries.
        assert request.await_count == 2
        # A subsequent real device report can now confirm and suppress the target.
        item._apply_config(deepcopy(item.state.config), source="0x62", notify=False)
        await setter(changed)
        assert request.await_count == 2
        item._cancel_write_verifications()
    asyncio.run(scenario())


def test_noop_uses_refreshed_state_and_does_not_bypass_validation():
    async def scenario():
        item = ready_manager()
        item._last_config_report_monotonic = None
        refreshed = config()
        refreshed.tlv_1018_value = base._scheduled_1018_value(power_w=900)
        refreshed.off_peak_charging_power_w = 900
        item._read_current_config = AsyncMock(return_value=refreshed)
        item._send_0x63_and_apply = AsyncMock()
        await item.async_set_off_peak_power(900)
        item._read_current_config.assert_awaited_once()
        item._send_0x63_and_apply.assert_not_awaited()
        with pytest.raises(ValueError):
            await item.async_set_off_peak_power(901)
        # An incomplete output table must still fail even if the target matches.
        item.state.config = protocol.parse_power_config(
            tlv(0x100D, tlv(0x1014, b"\x02\x01\x02") + b"\xff"), source_cmd_id=0x62
        )
        with pytest.raises(ValueError):
            await item.async_set_ac_output_enabled(False)
        item._send_0x63_and_apply.assert_not_awaited()
    asyncio.run(scenario())


def test_failed_ack_does_not_coalesce_retry_or_change_config():
    async def scenario():
        item = ready_manager()
        before = item.state.config.tlv_1018_value
        item._request = AsyncMock(return_value=response(
            0x63, protocol.build_keyed_header(timestamp_ms=1) + tlv(0x1018, b"\x01\x00\x00\x00")
        ))
        for _ in range(2):
            with pytest.raises(base.HomeAssistantError):
                await item.async_set_off_peak_power(900)
        assert item._request.await_count == 2
        assert item.state.config.tlv_1018_value == before
        assert not item._unconfirmed_config_writes
    asyncio.run(scenario())


@pytest.mark.parametrize("allow_readback", [False, True])
def test_real_verification_expiry_and_readback_allow_retry(allow_readback):
    async def scenario():
        item = ready_manager()
        item._request = AsyncMock(return_value=response(
            0x63, protocol.build_keyed_header(timestamp_ms=1) + tlv(0x1018, bytes(4))
        ))
        item._read_current_config = AsyncMock(return_value=config())
        await item.async_set_off_peak_power(900)
        pending = next(iter(item._pending_verifications.values()))
        pending.policy = base.load("write_policy").WriteVerificationPolicy(
            allow_readback=allow_readback, wait_for_report_s=0,
            timeout_source="test_passive_timeout",
        )
        await item._verification_tasks[pending.key]
        assert not item._pending_verifications
        assert item._read_current_config.await_count == int(allow_readback)
        assert item.state.reflection_confirmed is (False if allow_readback else None)
        await item.async_set_off_peak_power(900)
        assert item._request.await_count == 2
        item._cancel_write_verifications()
    asyncio.run(scenario())


class Client:
    address = base.TEST_BLE_ADDRESS

    def __init__(self):
        self.is_connected = True
        self.callback = None
        self.write_gatt_char = AsyncMock()

    async def start_notify(self, _uuid, callback):
        self.callback = callback

    async def stop_notify(self, _uuid):
        pass

    async def disconnect(self):
        self.is_connected = False


async def write(item):
    return await item._write_frame(
        seq=1, cmd_type=0x80, cmd_set=0x5A, cmd_id=0x62, payload=b"\x01"
    )


def test_queue_timeout_is_bounded_without_poisoning_live_transport(monkeypatch):
    monkeypatch.setattr(base.manager_transport_mod, "WRITE_LOCK_TIMEOUT", 0.01)
    async def scenario():
        item = base.make_manager()
        client = item._client = Client()
        await item._write_lock.acquire()
        with pytest.raises(base.manager_mod.DjiPowerConnectionError, match="queue timed out"):
            await write(item)
        assert item._write_lock.locked()  # The waiter must not release another writer's lock.
        assert item._transport_unhealthy_reason is None
        assert item._gatt_traffic.write_lock_timeout_count == 1
        assert item._gatt_traffic.backend_write_timeout_count == 0
        assert item._gatt_traffic.write_waiters == 0
        client.write_gatt_char.assert_not_awaited()
        item._write_lock.release()
        await write(item)
        assert item._gatt_traffic.write_completions_by_command == {"0x62": 1}
    asyncio.run(scenario())


def test_cancelled_and_old_generation_waiters_never_write(monkeypatch):
    async def scenario():
        item = base.make_manager()
        old = item._client = Client()
        await item._write_lock.acquire()
        pending = asyncio.create_task(write(item))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert item._gatt_traffic.write_waiters == 0
        assert item._write_lock.locked()
        pending = asyncio.create_task(write(item))
        await asyncio.sleep(0)
        new = item._client = Client()
        item._connection_generation += 1
        item._write_lock.release()
        with pytest.raises(base.manager_mod.DjiPowerConnectionError, match="connection changed"):
            await pending
        old.write_gatt_char.assert_not_awaited()
        new.write_gatt_char.assert_not_awaited()
        assert not item._write_lock.locked()
        assert item._gatt_traffic.stale_write_rejected_count == 1
    asyncio.run(scenario())


def test_subscription_isolation_and_setup_failure_phase(monkeypatch):
    async def scenario():
        item = base.make_manager()
        first, second = Client(), Client()
        device = base.BLEDevice(item.address, "Test")
        item._resolve_device_for_connection = AsyncMock(return_value=device)
        item._maybe_cleanup_stale_connections = AsyncMock()
        item._establish_client = AsyncMock(side_effect=[first, second])
        item._authenticate = AsyncMock()
        item._wait_initial_config_report = AsyncMock()
        item._read_initial_config = AsyncMock(return_value=config())
        await item._connect_auth_and_init()
        old_callback = first.callback
        await item.async_disconnect(reason="test")
        old_callback(None, bytearray(b"invalid"))
        assert item._last_notify_monotonic is None
        await item._connect_auth_and_init()
        generation = item._connection_generation
        future = asyncio.get_running_loop().create_future()
        item._pending[(generation, 77)] = (0x5A, 0x60, future)
        wire = response(0x60, bytes(20), 77).raw
        old_callback(None, bytearray(wire))
        assert not future.done()
        second.callback(None, bytearray(wire))
        assert future.done()
        assert item._gatt_traffic.stale_notification_count == 2
        await item.async_disconnect(reason="test")

        third = Client()
        item._establish_client = AsyncMock(return_value=third)
        async def failing_read():
            third.is_connected = False
            item._handle_disconnected_callback(third)
            raise base.manager_mod.DjiPowerConnectionError("test disconnect")
        item._read_initial_config = failing_read
        with pytest.raises(base.manager_mod.DjiPowerConnectionError):
            await item._connect_auth_and_init()
        assert item.state.last_connection_failure_phase == "initial_config"
        failures = [
            event
            for event in item.connection_event_history
            if event["event"] == "connect_attempt_failed"
        ]
        assert failures[-1]["failure_phase"] == "initial_config"
    asyncio.run(scenario())


def test_find_device_uses_current_device_then_event_wait_and_retains_gate(monkeypatch):
    async def scenario():
        item = base.make_manager()
        device = base.BLEDevice(item.address, "Test")
        info = SimpleNamespace(address=item.address, device=device)

        def get_device(*_args, **_kwargs):
            return device

        process = AsyncMock(return_value=info)
        monkeypatch.setattr(
            base.ha_bluetooth, "async_ble_device_from_address", get_device
        )
        monkeypatch.setattr(
            base.ha_bluetooth,
            "async_process_advertisements",
            process,
            raising=False,
        )
        monkeypatch.setattr(
            base.ha_bluetooth,
            "BluetoothScanningMode",
            SimpleNamespace(PASSIVE="passive"),
            raising=False,
        )
        assert await item._find_device() is device
        process.assert_not_awaited()

        def no_device(*_args, **_kwargs):
            return None

        monkeypatch.setattr(
            base.ha_bluetooth, "async_ble_device_from_address", no_device
        )
        assert await item._find_device() is device
        matcher, match_dict, mode = process.call_args.args[1:4]
        assert matcher(info)
        assert not matcher(SimpleNamespace(address="02:00:00:00:00:02"))
        assert match_dict == {"address": item.address, "connectable": True}
        assert mode == "passive"
        process.side_effect = TimeoutError
        assert await item._find_device() is device  # Existing one-shot cache fallback.
        with pytest.raises(base.manager_mod.DjiPowerConnectionError):
            await item._find_device()
        item._last_ble_device = device
        item._cached_device_retry_used = False
        item._fresh_advertisement_required = True
        with pytest.raises(base.manager_mod.DjiPowerConnectionError):
            await item._find_device(allow_cached=False)
        assert item._fresh_advertisement_required
    asyncio.run(scenario())


def test_delayed_ack_and_old_backend_timeout_cannot_affect_new_link(monkeypatch):
    monkeypatch.setattr(base.manager_transport_mod, "GATT_WRITE_TIMEOUT", 0.01)

    async def scenario():
        item = base.make_manager()
        first = item._client = Client()
        frame = response(0x62, b"", 91)
        item._schedule_0x62_ack(frame)
        item._connection_generation += 1
        await asyncio.gather(*item._ack_tasks)
        first.write_gatt_char.assert_not_awaited()
        assert item._gatt_traffic.ack_scheduled_count == 1
        assert item._gatt_traffic.stale_write_rejected_count == 1

        started = asyncio.Event()

        async def blocked_write(*_a, **_kw):
            started.set()
            await asyncio.Event().wait()
        first.write_gatt_char.side_effect = blocked_write
        task = asyncio.create_task(write(item))
        await started.wait()
        item._client = Client()
        item._connection_generation += 1
        with pytest.raises(base.manager_mod.DjiPowerConnectionError, match="write timed out"):
            await task
        assert item._transport_unhealthy_reason is None
        assert item.state.last_error is None
        assert item._gatt_traffic.backend_write_timeout_count == 1
        assert not item._write_lock.locked()
        snapshot = base.load("manager_diagnostics").manager_runtime_snapshot(item)
        assert snapshot["gatt_traffic"]["write_attempts_by_command"] == {"0x62": 1}
        assert snapshot["gatt_traffic"]["scope"] == "manager_runtime_since_setup"
        snapshot["gatt_traffic"]["write_attempts_by_command"].clear()
        assert item._gatt_traffic.write_attempts_by_command == {"0x62": 1}
    asyncio.run(scenario())


def test_event_resolution_propagates_cancellation(monkeypatch):
    async def scenario():
        started, ended = asyncio.Event(), asyncio.Event()

        async def process(*_a):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                ended.set()

        def no_device(*_args, **_kwargs):
            return None

        monkeypatch.setattr(
            base.ha_bluetooth, "async_ble_device_from_address", no_device
        )
        monkeypatch.setattr(
            base.ha_bluetooth,
            "async_process_advertisements",
            process,
            raising=False,
        )
        monkeypatch.setattr(
            base.ha_bluetooth,
            "BluetoothScanningMode",
            SimpleNamespace(PASSIVE="passive"),
            raising=False,
        )
        item = base.make_manager()
        task = asyncio.create_task(item._find_device())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ended.is_set()
        assert item._last_ble_device is None
    asyncio.run(scenario())
