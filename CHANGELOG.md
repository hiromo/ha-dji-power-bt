# Changelog

This file records user-visible changes to public releases of DJI Power
Bluetooth. Development milestones and the public compatibility baseline are in
[`docs/release-history.md`](docs/release-history.md).

The project follows the principle of keeping a changelog: entries describe
notable user impact rather than every internal code change.

## Unreleased

## 0.7.42 - 2026-12-23

- Reconnect backoff now resets after 60 continuous seconds of readiness.
  Short-lived links and failed health checks advance the existing 10, 20,
  30 and 60 second retry sequence alongside failed connection attempts.
- Diagnostics now include station rules on all models and SDC1 and SDC2
  output details on Power 2000, without extra Bluetooth requests.
- Diagnostics now report `0x1018` offset 34 as
  `config.unknown_0x1018_power_w_at_34_candidate` (formerly
  `config.unknown_0x1018_step_candidate_w`). Removed
  `reported_0x1018_offset_34_candidate_w` and `candidate_matches_configured`
  from `off_peak_charging_power_step`. The charging step remains unchanged.
- Simplified setup instructions and listed Power Auro 2000 Elite among
  hardware-tested models. The original Power 1000 with the communication
  module is currently unsupported.

## 0.7.41 - 2026-12-11

- Lower the experimental off-peak charging minimum override to 0 W on Power
  2000 and Power Auro 2000 Elite. See the [Auro field observations](docs/protocol/model-differences.md#off-peak-charging-power-below-200-w)
  for behavior with and without a bypass load.
- On Power Auro 2000 Elite, keep the last displayed energy settings for up to
  25 seconds when a partial configuration report omits them. New settings
  appear immediately, and writes still use the current report.

## 0.7.40 - 2026-11-26

- Add DJI Power Auro 2000 Elite support, including scheduled charging,
  tariff schedules and electricity prices.
- Add per-port output controls for the DJI Power 1000 Mini.
- On Power 2000 and Power Auro 2000 Elite, allow an experimental per-device
  off-peak charging minimum of 200–600 W in 10 W steps. Using a setting
  below the station's minimum is outside the manufacturer's warranty coverage.
- Preserve the requested off-peak charging target when charging is disabled.
  The number entity exposes the station's own setpoint and minimum through
  `reported_power_w` and `reported_min_w`.

## 0.7.34 - 2026-10-16

- Reduce the broad 61-byte configuration read from two requests to one on
  initial connection and reconnect for all models. Keep both short table reads
  duplicated; real-device recovery improvement remains unvalidated.

## 0.7.33 - 2026-10-13

- Shorten reconnect backoff to 10, 20, 30, and at most 60 seconds, continuing
  retries while BLE is enabled and resetting after successful initialization.
- Add pre-disconnect connection state and backend disconnect-call duration to
  existing bounded diagnostic events, including cancelled and skipped calls.

- Follow the observed DJI Home initialization order on connect/reconnect:
  two session requests, authentication, two
  61-byte configuration reads, then two reads each of 0x1001 and 0x1004.
  Do not require an initial 0x62 report; continue ACKing reports during setup.
- Keep ordinary entities unavailable and suppress partial values/attributes until
  initialization completes. Reject premature setting actions, including direct
  services, and publish the latest buffered state on readiness.

## 0.7.32 - 2026-09-11

- Suppressed redundant setting writes, including repeated automation calls,
  while preserving device-report verification and retrying values that remain
  unconfirmed.
- Separated GATT write-queue and backend-operation timeouts so local queue
  congestion alone no longer marks the active Bluetooth transport unhealthy.
- Rejected stale notifications, queued writes, and delayed configuration ACKs
  after a replacement BLE connection has been adopted.
- Replaced normal device-resolution polling with Home Assistant's event-driven
  advertisement wait and removed the connector's deprecated, unused device
  callback.
- Added runtime diagnostics for per-command writes, completed backend writes,
  queue/backend timeouts and latency maxima, ACK task depth, suppressed writes,
  and stale-operation rejections.
- Preserved the current DJI application traffic: initial `0x60` request,
  conditional `0x62` ACK, connection parameters, and watchdog threshold are
  unchanged while the new diagnostics gather field evidence.

## 0.7.31 - 2026-09-10

- Added `dji_power_bt.set_tariff_schedule` for complete Power 2000 tariff-table
  replacement using an all-day preset or a detailed weekday/time period list.
- Removed the standalone `Tariff schedule profile` entity. Its read-only
  classification is now the `preset_match` attribute of `Tariff time slots`;
  the two disabled-by-default all-day buttons remain as convenience wrappers
  around the new action.
- Renamed the pre-public integration domain to `dji_power_bt` and the GitHub
  repository to `ha-dji-power-bt`; the user-facing name remains DJI Power
  Bluetooth.
- Added HACS custom-repository metadata, installation instructions, and
  automated HACS/Hassfest validation.
- Reorganized and translated the public documentation into English.
- Documented verified Power 2000 Scheduled-period behavior, tariff presets, the
  combined scheduled-energy action, Bluetooth capacity/reconnect behavior, and
  pair-key security and recovery guidance.
- Clarified that DJI Home conflicts only when it occupies the same station's
  Bluetooth connection; Wi-Fi and cloud access can remain active.
- Added the Apache License 2.0 project license and documented the sustained
  real-environment testing period that began in early June 2026.

## Public release baseline

The first public compatibility baseline uses integration domain
`dji_power_bt`, manifest version `0.7.31`, and Home Assistant config-entry
version `1`. Pre-public config-entry versions and the retired `dji_power` domain
and `dji_power_bluetooth` domain are development history and are not supported
migration sources.

Published version notes will also be available from
[GitHub Releases](https://github.com/hiromo/ha-dji-power-bt/releases).
