"""Execute powered-off discovery, authentication retry and shutdown paths."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import test_manager_v070 as base
from test_ble_reliability import Client


@pytest.fixture
def scanner(monkeypatch):
    active = []
    registered = asyncio.Event()

    def register(_hass, callback, matcher, mode):
        assert matcher == {"address": base.TEST_BLE_ADDRESS, "connectable": True}
        assert mode == "passive"
        assert not active
        active.append(callback)
        registered.set()
        return lambda: active.remove(callback)

    def advertisement(**kwargs):
        return SimpleNamespace(**{
            "address": base.TEST_BLE_ADDRESS,
            "device": base.BLEDevice(base.TEST_BLE_ADDRESS, "Station"),
            "connectable": True,
            "time": asyncio.get_running_loop().time(),
            **kwargs,
        })

    async def next_callback():
        await asyncio.wait_for(registered.wait(), 2)
        registered.clear()
        # A new observation must be strictly later even on coarse loop clocks.
        await asyncio.sleep(0.03)
        return active[0]

    monkeypatch.setattr(base.ha_bluetooth, "async_register_callback", register, raising=False)
    monkeypatch.setattr(
        base.ha_bluetooth, "BluetoothScanningMode",
        SimpleNamespace(PASSIVE="passive"), raising=False,
    )
    monkeypatch.setattr(
        base.ha_bluetooth, "async_process_advertisements",
        AsyncMock(side_effect=TimeoutError), raising=False,
    )
    yield SimpleNamespace(active=active, next=next_callback, info=advertisement)
    assert not active


def test_long_off_auth_timeout_and_recovery_in_one_runner(scanner, monkeypatch):
    monkeypatch.setattr(base.manager_connection_mod, "UNEXPECTED_DISCONNECT_SETTLE_SECONDS", 0)
    monkeypatch.setattr(base.manager_connection_mod, "REAPPEARANCE_GRACE_SECONDS", 0.05)

    async def scenario():
        item = base.make_manager()
        loop = asyncio.get_running_loop()
        old = item._client = Client()
        item.state.connected = item.state.authenticated = True
        item.state.connection_phase = "ready"
        item._mark_connection_ready()
        old.is_connected = False
        item._handle_disconnected_callback(old)
        item._advertisement_gate_since = loop.time() - 7 * 3600
        first, second = Client(), Client()
        item._establish_client = AsyncMock(side_effect=[first, second])
        item._read_initial_config = AsyncMock()
        item._wait_retry_delay = AsyncMock()
        ready = asyncio.Event()

        async def authenticate():
            if item._client is first:
                raise TimeoutError("no response")
            item.state.authenticated = True

        item._authenticate = authenticate
        item.async_add_listener(lambda: ready.set() if item.is_ready else None)
        await item.async_start()
        try:
            callback = await scanner.next()
            assert item._retired_client is None
            assert not item._connection_operation_lock.locked()
            assert item.state.consecutive_connect_failures == 0
            callback(scanner.info(time=loop.time() - 120), None)
            callback(scanner.info(connectable=False), None)
            callback(scanner.info(address="00:00:00:00:00:00"), None)
            await asyncio.sleep(0)
            assert scanner.active
            returned = scanner.info()
            callback(returned, None)
            callback(scanner.info(), None)
            await asyncio.sleep(0)
            assert not scanner.active
            assert item.state.connection_phase == "reappearance_grace"
            assert not item._connection_operation_lock.locked()
            item._establish_client.assert_not_awaited()

            callback = await scanner.next()
            assert not first.is_connected
            assert item.state.last_connection_failure_phase == "authenticating"
            assert item._fresh_advertisement_required and item._last_ble_device is None
            item._wait_retry_delay.assert_awaited_once_with(10)
            callback(returned, None)  # recent, but older than the failed session
            await asyncio.sleep(0)
            assert item._establish_client.await_count == 1
            fresh = scanner.info()
            callback(fresh, None)
            await asyncio.wait_for(ready.wait(), 2)
            item._establish_client.assert_awaited_with(fresh.device)
            assert item.state.successful_reconnect_count == 1
            assert item.state.consecutive_connect_failures == 0
            assert not item._fresh_advertisement_required
            events = [e["event"] for e in item.connection_event_history]
            assert events.count("reappearance_grace_start") == 1
            assert "auth_timeout_reconnect_gate_armed" in events
        finally:
            await item.async_stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("during_grace", [False, True])
def test_disabled_while_station_absent_at_ha_start(scanner, monkeypatch, during_grace):
    async def scenario():
        item = base.make_manager()
        item._establish_client = AsyncMock()
        await item.async_start()
        callback = await scanner.next()
        assert item.state.connection_phase == "waiting_fresh_advertisement"
        if during_grace:
            monkeypatch.setattr(base.manager_connection_mod, "LONG_ABSENCE_SECONDS", 0)
            callback(scanner.info(), None)
            await asyncio.sleep(0)
            assert item.state.connection_phase == "reappearance_grace"
        await asyncio.wait_for(item.async_manual_disconnect(), 1)
        callback(scanner.info(), None)  # late callback after cancellation
        assert not scanner.active
        assert not item._fresh_advertisement_required
        assert item._advertisement_gate_since is None
        assert not item._connect_lock.locked()
        assert item.state.consecutive_connect_failures == 0
        item._establish_client.assert_not_awaited()

    asyncio.run(scenario())


def test_post_gate_advertisement_during_backoff_is_usable(scanner, monkeypatch):
    async def scenario():
        item = base.make_manager()
        item._arm_advertisement_gate(asyncio.get_running_loop().time() - 10)
        valid = scanner.info(time=asyncio.get_running_loop().time() - 2)
        monkeypatch.setattr(
            base.ha_bluetooth, "async_last_service_info",
            lambda *_a, **_kw: SimpleNamespace(**vars(valid), source="proxy",
                                               name="Station", manufacturer_data={}),
        )
        assert await item._resolve_device_for_connection(1) is valid.device
        assert not scanner.active
        assert not item._fresh_advertisement_required

    asyncio.run(scenario())
