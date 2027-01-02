"""Home Assistant-facing manager for one DJI Power device.

The manager keeps the public control API and owns shared state. Connection,
transport and payload-capture internals are split into focused mixins.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable
import logging
from typing import Any
import weakref

from bleak import BleakClient
from bleak.backends.device import BLEDevice

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CONF_ADDRESS, CONF_DEVICE_NAME, CONF_LOCAL_AUTH_KEY, CONF_MODEL, CONF_MODEL_CODE,
    CONF_OFF_PEAK_MIN_OVERRIDE, OFF_PEAK_OVERRIDE_MODELS, OFF_PEAK_OVERRIDE_RANGE,
    CONF_SCAN_TIMEOUT, CONF_TELEMETRY_UPDATE_INTERVAL, DEFAULT_CAPTURE_DURATION_SECONDS,
    DEFAULT_CAPTURE_MAX_FRAMES, DEFAULT_SCAN_TIMEOUT, DEFAULT_TELEMETRY_UPDATE_INTERVAL,
    DOMAIN,
)
from .capabilities import (
    RuntimeFeature, capabilities_for_model_code, infer_model_code, model_name_for_code,
)
from .manager_connection import ManagerConnectionMixin
from .manager_constants import (
    CONFIG_CACHE_MAX_AGE_SECONDS, CONNECTION_EVENT_HISTORY_LIMIT,
    OFF_PEAK_RESEND_INTERVAL_SECONDS, HMS_PATTERN_HISTORY_LIMIT, OUTPUT_TABLE_CACHE_MAX_AGE_SECONDS,
)
from .manager_payload import ManagerPayloadMixin
from .manager_transport import ManagerTransportMixin
from .manager_types import (
    DjiPowerAuthError, DjiPowerConnectionError, DjiPowerState, GattTrafficStats,
    PendingVerification,
)
from .manager_utils import classify_connection_exception as _classify_connection_exception
from .manager_utils import utcnow_iso
from .protocol import (
    DumlFrame, DumlReassembler, PowerConfig, build_0x63_1005_payload_from_config,
    build_0x63_charging_mode_payload_from_config, build_0x63_output_payload_from_config,
    build_0x63_payload_from_config, build_0x63_tariff_schedule_payload,
    make_tariff_slots_from_periods, make_tariff_slots_from_preset,
    normalize_address, update_0x1005_charge_limit, update_0x1005_discharge_limit,
    update_0x1018_energy_optimization_mode, update_0x1018_off_peak_charge_enabled,
    update_0x1018_off_peak_power, update_0x1018_peak_discharge_enabled,
    tariff_schedule_signature, validate_local_auth_key,
)
from .protocol_config import (
    DISPLAY_SETTINGS, ENERGY_SWITCH_LENGTHS, build_display_setting_payload,
    build_energy_setting_payload, effective_off_peak_minimum, tariff_price_units,
)
from .write_policy import (
    ACTIVE_WRITE_VERIFICATION, OFF_PEAK_POWER_WRITE_VERIFICATION, PERIODIC_TARIFF_VERIFICATION, snapshot_is_fresh,
)

_LOGGER = logging.getLogger(__name__)


class DjiPowerManager(ManagerConnectionMixin, ManagerPayloadMixin, ManagerTransportMixin):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        connection_operation_lock: asyncio.Lock,
        domain_runtime: Any | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.address = normalize_address(entry.data[CONF_ADDRESS])
        self.device_name = entry.data.get(CONF_DEVICE_NAME) or entry.title
        stored_code = entry.data.get(CONF_MODEL_CODE)
        self.model_code = (
            int(stored_code)
            if isinstance(stored_code, int)
            else infer_model_code(entry.data.get(CONF_MODEL))
        )
        self.model = model_name_for_code(self.model_code)
        self.local_auth_key = validate_local_auth_key(entry.data[CONF_LOCAL_AUTH_KEY])
        self.scan_timeout = float(entry.data.get(CONF_SCAN_TIMEOUT, DEFAULT_SCAN_TIMEOUT))
        self.telemetry_update_interval = float(
            entry.options.get(
                CONF_TELEMETRY_UPDATE_INTERVAL,
                entry.data.get(
                    CONF_TELEMETRY_UPDATE_INTERVAL,
                    DEFAULT_TELEMETRY_UPDATE_INTERVAL,
                ),
            )
        )
        self.capabilities = capabilities_for_model_code(self.model_code)
        # Never pass the user-visible name to the connection layer. This stable
        # label is for logs only and cannot collide when two devices share a name.
        self.connector_name = f"DJI Power [{self.address}]"

        self.state = DjiPowerState(
            ble_enabled=True,
            connector_name=self.connector_name,
        )

        self._listeners: list[Callable[[], None]] = []
        self._pending: dict[tuple[int, int], tuple[int, int, asyncio.Future[DumlFrame]]] = {}
        self._connection_generation = 0
        self._reassembler = DumlReassembler()
        self._client: BleakClient | None = None
        self._retired_client: BleakClient | None = None
        self._expected_disconnect_client_ids: dict[
            int, tuple[weakref.ReferenceType[BleakClient], float]
        ] = {}
        self._last_ble_device: BLEDevice | None = None
        self._last_notify_monotonic: float | None = None
        self._ever_connected = False
        self._ever_ready = False
        self._retry_wakeup = asyncio.Event()
        self._runner_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._connect_lock = asyncio.Lock()
        self._connection_operation_lock = connection_operation_lock
        self._domain_runtime = domain_runtime
        self._write_lock = asyncio.Lock()
        self._gatt_traffic = GattTrafficStats()
        self._write_lock_acquired_monotonic: float | None = None
        self._write_lock_context: str | None = None
        self._operation_lock = asyncio.Lock()
        self._transport_unhealthy_reason: str | None = None
        self._next_seq = 0x2711
        override = entry.options.get(CONF_OFF_PEAK_MIN_OVERRIDE)
        self.off_peak_min_override = (
            int(override) if self.model_code in OFF_PEAK_OVERRIDE_MODELS
            and override in OFF_PEAK_OVERRIDE_RANGE else None
        )
        self._held_off_peak_w: int | None = None
        self._off_peak_sent_at = 0.0
        self.reported_off_peak_w: int | None = None
        self._reported_off_peak_bounds: tuple[int, int] | None = None
        self._energy_display_fallback: PowerConfig | None = None
        self._energy_display_timer: asyncio.TimerHandle | None = None
        self._config_generation = 0
        self._last_config_report_monotonic: float | None = None
        self._unconfirmed_config_writes: dict[int, str] = {}
        self._verification_revisions: dict[str, int] = {}
        self._pending_verifications: dict[str, PendingVerification] = {}
        self._verification_tasks: dict[str, asyncio.Task[None]] = {}
        self._write_history: deque[dict[str, Any]] = deque(maxlen=20)
        self._telemetry_publish_timer: asyncio.TimerHandle | None = None
        self._last_telemetry_publish_monotonic: float | None = None
        self._telemetry_publish_pending = False
        self._latest_payloads: dict[str, dict[str, Any]] = {}
        self._capture_frames: deque[dict[str, Any]] = deque()
        self._capture_active_until_monotonic: float | None = None
        self._capture_max_frames = DEFAULT_CAPTURE_MAX_FRAMES
        self._capture_started_at: str | None = None
        self._capture_finished_at: str | None = None
        self._ack_tasks: set[asyncio.Task[bool]] = set()
        self._hms_pattern_history: deque[dict[str, Any]] = deque(
            maxlen=HMS_PATTERN_HISTORY_LIMIT
        )
        self._hms_full_parse_count = 0
        self._hms_fast_path_hit_count = 0
        self._last_hms_body: bytes | None = None
        self._cached_device_retry_used = False
        self._last_stale_cleanup_failure_count = 0
        self._local_connection_event_history: deque[dict[str, Any]] = deque(
            maxlen=CONNECTION_EVENT_HISTORY_LIMIT
        )
        self._local_next_connection_event_id = 1
        self._local_next_connection_attempt_id = 1
        self._active_connection_attempt_id: int | None = None
        self._active_connection_attempt_started_monotonic: float | None = None
        self._active_connection_failure_phase: str | None = None
        self._unexpected_disconnect_monotonic: float | None = None
        self._reconnect_not_before_monotonic: float | None = None
        self._fresh_advertisement_required = False
        self._advertisement_gate_since: float | None = None
        self._fresh_advertisement_received_at: str | None = None

    @property
    def is_ready(self) -> bool:
        """Allow ordinary controls/publication only on a fully initialized link."""
        return (
            self.state.ble_enabled
            and self.state.connected
            and self.state.authenticated
            and self.state.connection_phase == "ready"
        )

    async def async_start(self) -> None:
        if self._runner_task and not self._runner_task.done():
            return
        self._stopping = False
        self._record_connection_event("manager_start")
        self._runner_task = self.hass.loop.create_task(self._run_loop())

    async def async_stop(self) -> None:
        """Stop reconnect loop and release the BLE connection as cleanly as possible."""
        self._stopping = True
        self._record_connection_event("manager_stop_requested")
        self._cancel_write_verifications()
        self._cancel_ack_tasks()
        self._cancel_telemetry_publish()
        await self._cancel_runner_task()
        await self.async_disconnect(reason="stop")
        self._record_connection_event("manager_stopped")

    async def _cancel_runner_task(self) -> None:
        task = self._runner_task
        self._runner_task = None
        if task is None or task.done() or task is asyncio.current_task():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update_callback)

        def remove() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return remove

    def _notify_listeners(self) -> None:
        for listener in list(self._listeners):
            listener()

    @property
    def off_peak_charging_power_step_w(self) -> int:
        """Return the verified model-profile step for numeric off-peak power."""
        step = self.capabilities.off_peak_charging_power_step_w
        if step is None or step <= 0:
            raise HomeAssistantError(
                "Off-peak charging power step is not defined for this model"
            )
        return step

    @property
    def displayed_energy_config(self) -> PowerConfig | None:
        """Source of 0x1018 entity values only. Writes use state.config."""
        return self._energy_display_fallback or self.state.config

    @property
    def displayed_energy_mode(self) -> str:
        cfg = self.displayed_energy_config
        return cfg.energy_optimization_mode if cfg else "unknown"

    @property
    def effective_off_peak_min_w(self) -> int:
        cfg = self.displayed_energy_config
        minimum = cfg.off_peak_charge_power_min_w if cfg else None
        if minimum is None:
            return 600
        if self.off_peak_min_override is None:
            return minimum
        return effective_off_peak_minimum(
            minimum, self.off_peak_min_override, self.off_peak_charging_power_step_w
        )

    @property
    def displayed_off_peak_power_w(self) -> int | None:
        if self._held_off_peak_w is not None:
            return self._held_off_peak_w
        cfg = self.displayed_energy_config
        return cfg.off_peak_charging_power_w if cfg else None

    def _observe_off_peak_report(self, cfg: PowerConfig) -> None:
        minimum = cfg.off_peak_charge_power_min_w
        maximum = cfg.off_peak_charge_power_max_w
        if minimum is None or maximum is None:
            return
        bounds = (minimum, maximum)
        reported = cfg.off_peak_charging_power_w
        midpoint, remainder = divmod(minimum + maximum, 2)
        if (
            self._reported_off_peak_bounds != bounds
            or cfg.energy_optimization_mode != "scheduled"
            or reported not in (self._held_off_peak_w, midpoint, midpoint + remainder)
        ):
            self._held_off_peak_w = None
        self.reported_off_peak_w = reported
        self._reported_off_peak_bounds = bounds

    @property
    def charging_mode_options(self) -> list[str]:
        cfg = self.state.config
        if cfg is None:
            return []
        return [
            item.key for item in cfg.charging_modes if item.key in {"slow", "fast"}
        ]

    @property
    def energy_optimization_control_available(self) -> bool:
        cfg = self.displayed_energy_config
        return bool(
            self.is_ready
            and self.capabilities.has_energy_optimization
            and cfg is not None
            and cfg.tlv_1018_value is not None
            and cfg.energy_optimization_mode in {"disabled", "scheduled"}
        )

    @property
    def tariff_preset_control_available(self) -> bool:
        """Return whether this model has a usable tariff configuration."""
        return bool(
            self.is_ready
            and self.model_code in (0x94, 0x9E)
            and self.capabilities.has_tariff_slots
            and self.state.config is not None
            and (self.model_code != 0x9E or self.state.config.auro_tariff_table_valid)
        )

    def is_runtime_feature_available(self, feature: RuntimeFeature) -> bool:
        if not self.is_ready:
            return False
        scheduled_features = {
            RuntimeFeature.OFF_PEAK_CHARGING,
            RuntimeFeature.PEAK_DISCHARGING,
            RuntimeFeature.OFF_PEAK_CHARGING_POWER,
            RuntimeFeature.TARIFF_PERIOD,
            RuntimeFeature.TARIFF_TIME_SLOTS,
        }
        if feature in scheduled_features:
            return self.displayed_energy_mode == "scheduled"
        return True

    # ------------------------------------------------------------------
    # Public controls used by entities
    # ------------------------------------------------------------------

    async def async_set_ble_enabled(self, enabled: bool) -> None:
        self._record_connection_event(
            "ble_control_changed", details={"enabled": enabled}
        )
        self.state.ble_enabled = enabled
        self._notify_listeners()
        if not enabled:
            self._stopping = True
            self._retry_wakeup.set()
            await self._cancel_runner_task()
            await self.async_disconnect(reason="manual_disable")
            return

        # Manual reconnect is also an operator-requested circuit-breaker reset.
        self.state.consecutive_connect_failures = 0
        self.state.last_retry_delay_s = None
        self._retry_wakeup.set()
        if not self._runner_task or self._runner_task.done():
            await self.async_start()

    async def async_manual_disconnect(self) -> None:
        await self.async_set_ble_enabled(False)

    async def async_manual_reconnect(self) -> None:
        await self.async_set_ble_enabled(True)

    async def async_set_scheduled_energy_settings(
        self,
        *,
        energy_optimization_mode: str | None = None,
        peak_discharging: bool | None = None,
        off_peak_charging: bool | None = None,
        off_peak_charging_power: int | None = None,
    ) -> None:
        await self._set_scheduled_fields(
            verification_key="scheduled_energy_settings",
            energy_optimization_mode=energy_optimization_mode,
            peak_discharging=peak_discharging,
            off_peak_charging=off_peak_charging,
            off_peak_charging_power=off_peak_charging_power,
        )

    async def _set_scheduled_fields(
        self, *, verification_key: str, energy_optimization_mode: str | None = None,
        peak_discharging: bool | None = None, off_peak_charging: bool | None = None,
        off_peak_charging_power: int | None = None,
    ) -> None:
        """Update multiple known 0x1018 fields in one read-modify-write."""
        if all(
            value is None
            for value in (
                energy_optimization_mode,
                peak_discharging,
                off_peak_charging,
                off_peak_charging_power,
            )
        ):
            raise HomeAssistantError(
                "At least one scheduled energy setting is required"
            )

        async with self._operation_lock:
            await self._ensure_ready()
            cfg = await self._config_for_write(
                required_tlv=0x1018,
                max_age_s=CONFIG_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_1018_bulk_prewrite",
            )
            if cfg.tlv_1018_value is None:
                raise HomeAssistantError("0x1018 TLV not available")
            if cfg.energy_optimization_mode not in {"disabled", "scheduled"}:
                raise HomeAssistantError(
                    "The device is using an unsupported energy optimization mode; "
                    "change it with DJI Home before controlling it from Home Assistant"
                )

            effective_mode = (
                energy_optimization_mode
                if energy_optimization_mode is not None
                else cfg.energy_optimization_mode
            )
            scheduled_fields_requested = any(
                value is not None
                for value in (
                    peak_discharging,
                    off_peak_charging,
                    off_peak_charging_power,
                )
            )
            if scheduled_fields_requested and effective_mode != "scheduled":
                raise HomeAssistantError(
                    "Peak discharging, off-peak charging, and off-peak charging "
                    "power can only be changed when the resulting Energy "
                    "optimization mode is Scheduled periods"
                )

            new_1018 = cfg.tlv_1018_value
            held = self._held_off_peak_w
            # Compare against the effective setpoint even when the report contains
            # the midpoint. This also makes an explicit request for the midpoint a change.
            if held is not None:
                new_1018 = update_0x1018_off_peak_power(
                    new_1018, held, step_w=self.off_peak_charging_power_step_w,
                    minimum_override=self.off_peak_min_override,
                )
            changed_fields: set[str] = set()

            if energy_optimization_mode is not None:
                updated = update_0x1018_energy_optimization_mode(
                    new_1018, energy_optimization_mode
                )
                if updated != new_1018:
                    changed_fields.add("energy_optimization_mode")
                new_1018 = updated

            if peak_discharging is not None:
                updated = update_0x1018_peak_discharge_enabled(
                    new_1018, peak_discharging
                )
                if updated != new_1018:
                    changed_fields.add("peak_discharging")
                new_1018 = updated

            if off_peak_charging is not None:
                updated = update_0x1018_off_peak_charge_enabled(
                    new_1018, off_peak_charging
                )
                if updated != new_1018:
                    changed_fields.add("off_peak_charging")
                new_1018 = updated

            if off_peak_charging_power is not None:
                updated = update_0x1018_off_peak_power(
                    new_1018,
                    int(off_peak_charging_power),
                    step_w=self.off_peak_charging_power_step_w,
                    minimum_override=self.off_peak_min_override,
                )
                resend_due = (
                    held is not None
                    and new_1018[3] == 1  # Off-peak charging enabled in the outgoing record.
                    and asyncio.get_running_loop().time() - self._off_peak_sent_at
                    >= OFF_PEAK_RESEND_INTERVAL_SECONDS
                )
                first_low_request = (
                    held is None and cfg.off_peak_charge_power_min_w is not None
                    and off_peak_charging_power < cfg.off_peak_charge_power_min_w
                )
                if updated != new_1018 or resend_due or first_low_request:
                    changed_fields.add("off_peak_charging_power")
                new_1018 = updated

            # A repeated automation call with an already matching target must not
            # generate another full 0x1018 transaction.
            if self._skip_unchanged_config_write(0x1018, not changed_fields):
                return

            payload = build_0x63_payload_from_config(cfg, new_1018)
            verification_policy = (
                OFF_PEAK_POWER_WRITE_VERIFICATION
                if changed_fields == {"off_peak_charging_power"}
                or (
                    not changed_fields
                    and off_peak_charging_power is not None
                    and energy_optimization_mode is None
                    and peak_discharging is None
                    and off_peak_charging is None
                )
                else ACTIVE_WRITE_VERIFICATION
            )
            await self._send_0x63_and_apply(
                payload,
                expected_tlv=0x1018,
                verification_key=verification_key,
                expected_off_peak_power=(
                    int(off_peak_charging_power)
                    if off_peak_charging_power is not None
                    else None
                ),
                expected_off_peak_enabled=off_peak_charging,
                expected_peak_enabled=peak_discharging,
                expected_energy_mode=energy_optimization_mode,
                new_1018_value=new_1018,
                verification_policy=verification_policy,
            )

    async def async_set_off_peak_power(self, value_w: int) -> None:
        await self._set_scheduled_fields(verification_key="off_peak_charging_power", off_peak_charging_power=value_w)

    async def async_set_charge_limit(self, value_percent: int) -> None:
        async with self._operation_lock:
            await self._ensure_ready()
            cfg = await self._config_for_write(
                required_tlv=0x1005,
                max_age_s=CONFIG_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_1005_prewrite",
            )
            if cfg.tlv_1005_value is None:
                raise HomeAssistantError("0x1005 TLV not available")
            new_1005 = update_0x1005_charge_limit(cfg.tlv_1005_value, int(value_percent))
            if self._skip_unchanged_config_write(
                0x1005, new_1005 == cfg.tlv_1005_value
            ):
                return
            payload = build_0x63_1005_payload_from_config(cfg, new_1005)
            await self._send_0x63_and_apply(
                payload,
                expected_tlv=0x1005,
                verification_key="charge_limit",
                expected_charge_limit=int(value_percent),
                new_1005_value=new_1005,
            )

    async def async_set_discharge_limit(self, value_percent: int) -> None:
        async with self._operation_lock:
            await self._ensure_ready()
            cfg = await self._config_for_write(
                required_tlv=0x1005,
                max_age_s=CONFIG_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_1005_prewrite",
            )
            if cfg.tlv_1005_value is None:
                raise HomeAssistantError("0x1005 TLV not available")
            new_1005 = update_0x1005_discharge_limit(cfg.tlv_1005_value, int(value_percent))
            if self._skip_unchanged_config_write(
                0x1005, new_1005 == cfg.tlv_1005_value
            ):
                return
            payload = build_0x63_1005_payload_from_config(cfg, new_1005)
            await self._send_0x63_and_apply(
                payload,
                expected_tlv=0x1005,
                verification_key="discharge_limit",
                expected_discharge_limit=int(value_percent),
                new_1005_value=new_1005,
            )

    async def async_set_off_peak_charge_enabled(self, enabled: bool) -> None:
        await self._set_scheduled_fields(verification_key="off_peak_charging", off_peak_charging=enabled)

    async def async_set_peak_discharge_enabled(self, enabled: bool) -> None:
        await self._set_scheduled_fields(verification_key="peak_discharging", peak_discharging=enabled)

    async def async_set_output_interface_enabled(
        self, *, interface_type: int, port_index: int, enabled: bool
    ) -> None:
        async with self._operation_lock:
            await self._ensure_ready()
            # 0x100D behaves as a complete output-interface table. Reuse only a
            # recent device-reported table; otherwise refresh immediately before
            # changing one record so unrelated and future/unknown interfaces are
            # preserved.
            cfg = await self._config_for_write(
                required_tlv=0x100D,
                max_age_s=OUTPUT_TABLE_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_output_prewrite",
            )
            payload, updated_states = build_0x63_output_payload_from_config(
                cfg,
                interface_type=interface_type,
                port_index=port_index,
                enabled=enabled,
                single_port=self.model_code == 0x9E,
            )
            if self._skip_unchanged_config_write(
                0x100D, updated_states == cfg.output_interface_states
            ):
                return
            await self._send_0x63_and_apply(
                payload,
                expected_tlv=0x100D,
                verification_key=f"output_{interface_type:02x}_{port_index}",
                expected_output=(interface_type, port_index, enabled),
                updated_output_states=updated_states,
            )

    async def async_set_display_setting(self, field: str, option: str) -> None:
        """Serialize the three timeout selects sharing the same 0x100C record."""
        if (
            not self.capabilities.has_display_settings
            or field not in DISPLAY_SETTINGS
            or option not in DISPLAY_SETTINGS[field][1]
        ):
            raise HomeAssistantError("Unsupported display setting")
        async with self._operation_lock:
            await self._ensure_ready()
            # A late report can replace an acknowledged value before verification.
            # Refresh before a second edit would copy that older sibling field.
            pending = self._pending_verifications.get("property_0x100c")
            refresh = pending is not None and not self._config_matches_expected(pending.expected)
            cfg = await self._config_for_write(
                required_tlv=0x100C,
                max_age_s=-1 if refresh else CONFIG_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_display_prewrite",
            )
            raw = cfg.setting_records.get(0x100C)
            if raw is None:
                raise HomeAssistantError("Complete 0x100C record unavailable")
            payload, updated = build_display_setting_payload(raw, field, option)
            if self._skip_unchanged_config_write(0x100C, updated == raw):
                return
            await self._send_0x63_and_apply(
                payload, expected_tlv=0x100C, updated_setting=updated,
            )

    async def async_set_energy_setting(self, key: int, target: bool | int | float) -> None:
        """Change one observed energy-management property on a supported model."""
        if self.model_code not in (0x98, 0x9E) or (
            key not in ENERGY_SWITCH_LENGTHS and not (key == 0x1026 and self.model_code == 0x9E)
        ):
            raise HomeAssistantError("Unsupported energy management setting")
        async with self._operation_lock:
            await self._ensure_ready()
            cfg = await self._config_for_write(
                required_tlv=key, max_age_s=CONFIG_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_energy_setting_prewrite",
            )
            raw = cfg.setting_records.get(key)
            if raw is None:
                raise HomeAssistantError("Energy management record unavailable")
            value = bytearray(raw)
            if key == 0x1026:
                power = cfg.charging_power
                if power is None or not power.accepts(target):
                    raise HomeAssistantError("Charging power must match the reported range and step or its maximum")
                value[25:29] = int(target).to_bytes(4, "little")
            else:
                if cfg.energy_switch(key) is None or not isinstance(target, bool):
                    raise HomeAssistantError("Unrecognized energy switch state")
                value[1] = 1 if target else 2
            if self._skip_unchanged_config_write(key, value == raw):
                return
            await self._send_0x63_and_apply(
                build_energy_setting_payload(key, bytes(value)),
                expected_tlv=key,
                expected_setting=(key, int(target)),
                updated_setting=bytes(value),
            )

    async def async_set_ac_output_enabled(self, enabled: bool) -> None:
        await self.async_set_output_interface_enabled(
            interface_type=0x02, port_index=1, enabled=enabled
        )

    async def async_set_sdc_enabled(self, enabled: bool) -> None:
        await self.async_set_output_interface_enabled(
            interface_type=0x05, port_index=1, enabled=enabled
        )

    async def async_set_energy_optimization_mode(self, mode: str) -> None:
        await self._set_scheduled_fields(verification_key="energy_optimization", energy_optimization_mode=mode)

    async def async_set_charging_mode(self, mode: str) -> None:
        async with self._operation_lock:
            await self._ensure_ready()
            # 0x101E is also a complete selectable-mode table. Preserve every
            # record and only flip the selected-state bytes. A recent 0x62/0x60
            # snapshot is sufficient; stale or missing data is refreshed.
            cfg = await self._config_for_write(
                required_tlv=0x101E,
                max_age_s=OUTPUT_TABLE_CACHE_MAX_AGE_SECONDS,
                refresh_source="0x60_charging_mode_prewrite",
            )
            payload, updated_modes = build_0x63_charging_mode_payload_from_config(
                cfg, mode
            )
            if self._skip_unchanged_config_write(
                0x101E, updated_modes == cfg.charging_modes
            ):
                return
            await self._send_0x63_and_apply(
                payload,
                expected_tlv=0x101E,
                verification_key="charging_mode",
                expected_charging_mode=mode,
                updated_charging_modes=updated_modes,
            )

    async def async_set_tariff_schedule(
        self,
        *,
        preset: str | None = None,
        periods: list[dict[str, Any]] | None = None,
        flat_rate_electricity_price: float | int | str | None = None,
        currency: str | None = None,
    ) -> None:
        """Replace the complete tariff table from one preset or period list."""
        if (preset is None) == (periods is None):
            raise HomeAssistantError(
                "Specify exactly one of preset or periods for the tariff schedule"
            )
        auro = self.model_code == 0x9E
        if (flat_rate_electricity_price is None) != (currency is None):
            raise HomeAssistantError("Specify flat_rate_electricity_price and currency together")
        flat_rate = None
        try:
            if currency is not None:
                if not auro or currency not in ("EUR", "GBP"):
                    raise ValueError("Flat rate requires Auro and currency EUR or GBP")
                units = tariff_price_units(flat_rate_electricity_price)
                flat_rate = bytes([1 if currency == "EUR" else 2]) + units.to_bytes(4, "little") + b"\x01"
            updated_slots = (
                make_tariff_slots_from_preset(preset)
                if preset is not None
                else make_tariff_slots_from_periods(periods or [])
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

        if not auro and any(slot.price_units is not None for slot in updated_slots):
            raise HomeAssistantError("Period prices require Auro")
        async with self._operation_lock:
            await self._ensure_ready()
            if self.model_code not in (0x94, 0x9E) or not self.capabilities.has_tariff_slots:
                raise HomeAssistantError(
                    "Tariff schedule writes are only supported for DJI Power 2000 and Auro 2000 Elite"
                )

            # Use a recent device report for the full-table difference check.
            # Tariff writes replace the complete table and never merge periods.
            cfg = self.state.config
            if (auro and (cfg is None or not cfg.auro_tariff_table_valid)) or not snapshot_is_fresh(
                last_report_monotonic=self._last_config_report_monotonic,
                now_monotonic=asyncio.get_running_loop().time(),
                max_age_s=CONFIG_CACHE_MAX_AGE_SECONDS,
            ):
                cfg = await self._read_current_config()
                self._apply_config(cfg, source="0x60_tariff_prewrite", notify=False)

            if auro and (cfg is None or not cfg.auro_tariff_table_valid):
                raise HomeAssistantError("Complete Auro tariff table is unavailable")

            if self._skip_unchanged_config_write(
                0x1016,
                cfg is not None and (flat_rate is None or cfg.setting_records.get(0x102A) == flat_rate)
                and tariff_schedule_signature(cfg.tariff_slots, include_prices=auro)
                == tariff_schedule_signature(updated_slots, include_prices=auro),
            ):
                return

            try:
                payload, updated_slots = build_0x63_tariff_schedule_payload(
                    updated_slots, auro=auro, flat_rate=flat_rate
                )
            except ValueError as err:
                raise HomeAssistantError(str(err)) from err
            await self._send_0x63_and_apply(
                payload,
                expected_tlv=0x1016,
                verification_key=(
                    f"tariff_schedule_{preset}" if preset else "tariff_schedule"
                ),
                verify_period_prices=auro,
                expected_flat_rate=flat_rate,
                verification_policy=(
                    PERIODIC_TARIFF_VERIFICATION if flat_rate is not None else ACTIVE_WRITE_VERIFICATION
                ),
                expected_tariff_slots=updated_slots,
                updated_tariff_slots=updated_slots,
            )

    async def async_set_all_day_tariff(self, kind: str) -> None:
        """Compatibility wrapper for the two legacy preset buttons."""
        preset = {
            "peak": "all_day_peak",
            "off_peak": "all_day_off_peak",
        }.get(kind)
        if preset is None:
            raise HomeAssistantError(f"Unsupported tariff preset: {kind}")
        await self.async_set_tariff_schedule(preset=preset)

    async def async_start_payload_capture(
        self,
        *,
        duration_seconds: int = DEFAULT_CAPTURE_DURATION_SECONDS,
        max_frames: int = DEFAULT_CAPTURE_MAX_FRAMES,
    ) -> None:
        """Capture a bounded set of safe protocol payloads in memory.

        Authentication command 0x6A is never retained. Captured data is exposed
        only through Home Assistant diagnostics; no continuous file writer is used.
        """
        duration = max(1, min(300, int(duration_seconds)))
        self._capture_max_frames = max(1, min(1000, int(max_frames)))
        self._capture_frames = deque(maxlen=self._capture_max_frames)
        self._capture_started_at = utcnow_iso()
        self._capture_finished_at = None
        self._capture_active_until_monotonic = (
            asyncio.get_running_loop().time() + duration
        )
        self._notify_listeners()

    @property
    def device_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "identifiers": {(DOMAIN, self.address)},
            "name": self.device_name,
            "manufacturer": "DJI",
            "model": self.model,
            "connections": {(dr.CONNECTION_BLUETOOTH, self.address)},
        }
        if self.state.config and self.state.config.firmware:
            info["sw_version"] = self.state.config.firmware
        return info
