# Home Assistant integration surface

## Config entry

`dji_power_bt` and `DjiPowerConfigFlow.VERSION = 1` begin the public compatibility
contract. Pre-public domains and versions are unsupported migration sources; see
[ADR 0007](../decisions/0007-reset-public-config-entry-baseline.md). Config-entry
fields/version and entity unique IDs are compatibility surfaces, so incompatible
changes require an explicit migration and release-contract coverage. Entity
unique IDs use the normalized BLE address plus entity key and are independent of
the config-entry version.

Stored runtime data includes the normalized BLE address, model/code, device name,
local pair key, and optional serial number. Setup-only account credentials and
member tokens are not persisted.

The pair key is excluded from GUI surfaces and diagnostics. Administrators may
inspect the matching entry's `data.local_auth_key` in
`/config/.storage/core.config_entries` for read-only recovery; never edit
`.storage`. See [authentication](../protocol/authentication.md) for the complete
secret boundary.

The user step derives model codes from Home Assistant discovery advertisements
with DJI manufacturer data (`0x08AA`); users do not type addresses or models.
Authentication accepts DJI account lookup, member-token lookup, or a known
32-character hexadecimal pair key.

Home Assistant retains a Bluetooth-discovery flow at its current server-side
step. Closing the dialog does not abort it, so reopening can show the last form;
this is flow state, not a stored device preference.

Every later setup form provides `change_auth_method`. Submitting it clears
setup-only cloud credentials and returns to the method menu without requiring
credential fields. Because the integration cannot detect dialog closure, this
explicit action is the supported reset path.

### Resetting a pre-public development installation

Back up Home Assistant and confirm a pair key, DJI account, or member token can
register the device again. While the old integration is installed, delete its
entries in the UI; remove `/config/custom_components/dji_power` and
`/config/custom_components/dji_power_bluetooth`; install `dji_power_bt`;
restart; then re-register and verify dashboard/automation entity references. If
the new code was installed first, restore the old code long enough to remove its
entries through the UI. Never force a domain/version change in `.storage` or
install old and current directories together. See
[ADR 0007](../decisions/0007-reset-public-config-entry-baseline.md).

## Platforms

Current platforms:

```text
sensor
number
switch
select
binary_sensor
button
```

`entry.runtime_data` is the `DjiPowerManager` shared by these platforms.

## Availability principles

Ordinary data/control entities require BLE enabled, connected, authenticated,
and `connection_phase = ready`, plus a meaningful current value or runtime
feature availability. During initialization, received values remain internal;
entity values and device-derived attributes are not exposed. Initial reports
and telemetry do not publish listener updates. The ready transition publishes
the latest buffered state once, then normal telemetry throttling resumes.
Direct setting services enforce the same readiness condition and reject early
calls without sending packets or queuing deferred actions.

The BLE switch remains available while disconnected so a user can re-enable BLE.

The BLE connectivity binary sensor remains available as a diagnostic connectivity surface and reports connected + authenticated state.

Missing per-port telemetry is not converted to zero. If a port has not been reported, its value can remain unknown while the device itself is connected.

## Main sensors

Common user-facing sensors include:

- SoC
- total input power
- total output power
- AC input power (`ac_inlet_input_power_w`)
- AC output power (`ac_outlet_output_power_w`)
- USB output power
- SDC input/output when supported
- battery temperature
- remaining time
- firmware
- communication-module firmware

The usual entity mapping for confirmed AC directions is
`sensor.<device>_ac_input_power` from `ac_inlet_input_power_w` and
`sensor.<device>_ac_output_power` from `ac_outlet_output_power_w`.

Additional per-port, reverse-direction, battery-status/raw, XT60, SDC Lite, 12 V, last-notify, and protocol/diagnostic sensors may be disabled by default or remain diagnostic-only depending on confidence/support.

Do not expose `ac_inlet_output_power_w` or `ac_outlet_input_power_w` as normal entities until their semantics are confirmed.

USB-A and USB-C share one protocol aggregate. `usb_output_power` is the normal
aggregate entity. `usb_input_power` is enabled by default only for a capability
profile with confirmed USB-C input, currently Power 1000 Mini. Individual
USB-A/USB-C input/output entities are disabled by default. Missing port data is
unknown, a reported zero is `0 W`, and a disconnected manager makes the entity
unavailable.

Do not add separate USB-A and USB-C aggregate entities in parallel with the
protocol-group aggregate.

## Numbers

- `number.<device>_off_peak_charging_power`: Power 2000 and Power Auro 2000 Elite; device-reported maximum, optional per-entry minimum override, and a 10 W model-profile step;
- charge limit;
- discharge limit.

## Switches

- off-peak charging where supported and runtime-available;
- peak discharging where supported and runtime-available;
- AC output;
- SDC where controllable;
- integration BLE enable/disable.

## Selects

Power 2000, Power Auro 2000 Elite and Power 1000 Mini expose three timeout
selects with English labels. Automations use the option keys below.

| Entity key | Options |
|---|---|
| `screen_timeout` | `10_s`, `30_s`, `1_min`, `5_min`, `30_min`, `never` |
| `device_timeout` | `30_min`, `1_h`, `3_h`, `5_h`, `12_h`, `never` |
| `ac_output_timeout` | `30_min`, `1_h`, `3_h`, `5_h`, `12_h`, `never` |

These selects require a ready connection and a single complete 13-byte
[`0x100C` record](../protocol/commands.md#timeout-and-temperature-unit-writes-0x100c).
An unrecognized timeout shows as unknown until explicitly replaced.
Timeout writes preserve the station's temperature unit byte, including zero.
Use DJI Home to change the station unit. Home Assistant uses its own display
preferences.

Other selects include

- energy optimization mode on Power 2000 and Power Auro 2000 Elite;
- charging mode on supported models, currently verified on Power 1000 Mini using the device-reported 0x101E table.

## Buttons

Power 2000 and Power Auro 2000 Elite expose two tariff preset buttons:

- set all-day peak tariff;
- set all-day off-peak tariff.

Both buttons are configuration entities disabled by default. Each preset
replaces the complete device tariff table; it does not merge with a timetable
created in DJI Home. Enabling and pressing a preset therefore deliberately
overwrites DJI Home's Electricity price time period configuration.

The buttons are convenience wrappers around
`dji_power_bt.set_tariff_schedule` with `preset: all_day_peak` or
`preset: all_day_off_peak`. New automations should call the action directly;
the buttons remain available for manual dashboard use.

Each preset writes two everyday time slots, `00:00-23:59` and
`23:59-00:00`, because Power 2000 does not include the 23:59 minute in the
first range alone.

A protocol payload-capture diagnostic button exists but is disabled by default.

## Services

### `dji_power_bt.start_protocol_capture`

Fields:

- `device_id` required;
- `duration_seconds` optional, default 30, range 1-300;
- `max_frames` optional, default 100, range 1-1000.

Capture is memory-only/bounded. Sensitive authentication payloads are excluded.

### `dji_power_bt.set_scheduled_energy_settings`

Combined scheduled-energy service for Power 2000 and Power Auro 2000 Elite. Optional fields:

- `energy_optimization_mode`: `disabled` or `scheduled`;
- `peak_discharging`: boolean;
- `off_peak_charging`: boolean;
- `off_peak_charging_power`: watts.

The manager validates compatible mode/capability and performs a safe 0x1018 read-modify-write.

At least one field is required. Fields not supplied by the caller keep the
device-reported value. If all requested values already match, no BLE write is
sent. When off-peak charging power is the only changed field, the service uses
the passive high-frequency verification policy; otherwise it uses the active
low-frequency policy. Tariff slots are separate 0x1016/0x1017 records and are
outside this service.

Automations should prefer this combined service when changing more than one
scheduled-energy field. A single serialized read-modify-write avoids multiple
BLE transactions and intermediate setting combinations while preserving every
unspecified byte. The separate tariff table must be changed with a tariff
schedule action as a preceding or following action; there is no atomic transaction that
combines `0x1016/0x1017` tariff slots with `0x1018` scheduled-energy fields.

Example:

```yaml
action: dji_power_bt.set_scheduled_energy_settings
data:
  device_id: <DJI Power device ID>
  energy_optimization_mode: scheduled
  peak_discharging: false
  off_peak_charging: true
  off_peak_charging_power: 800
```

### `dji_power_bt.set_tariff_schedule`

Power 2000 and Auro tariff-table replacement action. It requires `device_id` and
exactly one of these input forms:

- `preset`: `all_day_peak` or `all_day_off_peak`;
- `periods`: one or more complete period objects containing `tariff`
  (`peak` or `off_peak`), `weekdays` (`mon` through `sun`), `start_time`, and
  `end_time`.

The supplied schedule replaces the complete device tariff table; it is never
merged with the current table or the DJI Home timetable. Times use whole-minute
precision. An end time earlier than the start time crosses midnight. Equal
start and end times, duplicate weekdays, and overlapping periods are rejected;
gaps are allowed. Frame limits are 64 periods on Power 2000 and 51 on Auro,
or 50 when the Auro flat-rate property shares the frame.

Preset example:

```yaml
action: dji_power_bt.set_tariff_schedule
data:
  device_id: <DJI Power device ID>
  preset: all_day_off_peak
```

Detailed example:

```yaml
action: dji_power_bt.set_tariff_schedule
data:
  device_id: <DJI Power device ID>
  periods:
    - tariff: off_peak
      weekdays: [mon, tue, wed, thu, fri]
      start_time: "00:00"
      end_time: "07:00"
    - tariff: peak
      weekdays: [mon, tue, wed, thu, fri]
      start_time: "07:00"
      end_time: "23:59"
```

Both all-day presets were verified on Power 2000 and Power Auro 2000 Elite.
On Power 2000, detailed period writes
reuse the observed 0x1017 record layout inside the 0x1016 write table and are
currently an inferred implementation; they have not yet received real-device
validation.

## Tariff period sensor

On both models, tariff-period evaluation uses reported 0x1017 slots plus the device-reported 0x1015 timezone offset. Local states include:

```text
disabled
peak
off_peak
none
unknown
```

If timezone is unknown, the calculated period is unknown. Tariff ranges are
end-exclusive, and a slot whose end time is not later than its start is treated
as crossing midnight. Therefore the two all-day preset slots cover every minute
without overlapping: the second slot alone covers 23:59-00:00.

The `Tariff time slots` sensor is the read model for the reported tariff table.
It remains disabled by default. Its state is the number of reported slots, and
its attributes include `slots`, `summary`, `timezone_offset_min`, and the
read-only `preset_match` value (`all_day_peak`, `all_day_off_peak`, or `other`).
The former standalone `Tariff schedule profile` entity is not exposed.
Automations that need the current preset classification should read
`preset_match`; automations that only need the tariff applying now should read
the `Tariff period` sensor.

## Firmware registry sync

Firmware decoded from common 0x1000 is synced into Home Assistant Device Registry after initialization completes, then on subsequent configuration reports. Entity platform setup may happen before that report, so registry synchronization is intentionally delayed/update-capable.

The `Firmware` and `Communication module firmware` sensors are diagnostic and
disabled by default. DJI Home labels the latter as its dongle version. The public
baseline uses the `communication_module_firmware` entity key.

## Diagnostics and redaction

Diagnostics should use `manager_diagnostics.py` snapshots rather than directly coupling to many manager private fields.

Sensitive data policy:

- redact BLE address in exported diagnostics where appropriate;
- redact serial number;
- exclude pair key and member token;
- exclude authentication command 0x6A payloads;
- redact known identifier TLV 0x100E.

### Station rules on all models

Download entry diagnostics while connected. `state.station_rules` lists
the zero-based rule numbers reported by the station in ascending order.
An empty list means a valid mask with no rules set. Null means unknown.
`state.station_rules_source` is null before a rule record arrives, then
`0x60` or `0x62`. A source with a null list indicates an invalid or
duplicate rule record. No additional read or payload capture is needed.
These numbers are diagnostic evidence only. Entity creation, availability
and write behavior still follow the existing model and runtime checks.

### Power 2000 SDC diagnostics

Download entry diagnostics while connected and inspect `state.sdc_diagnostics`
on Power 2000. No payload capture or additional BLE request is required.
Each section retains the latest observation of its own key from a structurally
valid configuration message. Its `source` identifies the 0x60 read or 0x62
report. Sections start at null and reset with the BLE protocol session.

- `rule_11.present` is true or false for a decoded rule set. Null means
  the rule record was ambiguous or could not be decoded.
- `output_table.sdc1` and `output_table.sdc2` list matching 0x1014 rows
  (type 5, indices 1 and 2). Each has `raw_state` and `enabled` (1 true,
  2 false, otherwise null). Multiple rows indicate duplicates. Duplicate
  tables yield null lists. Only treat an empty list as absent from this
  report when `complete` is true. Completeness describes parsing of the
  reported table, not hardware support.

Payload capture uses a bounded in-memory ring buffer and does not continuously
write capture files. The disabled-by-default diagnostic button starts the
default capture; `dji_power_bt.start_protocol_capture` allows explicit duration and
frame limits.

The disabled-by-default `battery_status_code` diagnostic sensor retains
attributes named `raw_0x3010_hex`, `raw_0x3020_hex`, and `raw_0x3050_hex` for
charging-inhibit investigation. These are evidence fields, not decoded
availability or inhibit reasons.

### Maintenance charging

Power 2000 and Power Auro 2000 Elite expose a read-only **Maintenance charging**
binary sensor (key `maintenance_charging`, enabled by default). It follows
the normal manager readiness boundary and is unavailable outside ready state.
The current broad 0x60 or 0x62 configuration snapshot supplies `0x1000[52]`.
The [inferred mapping](../protocol/packet-format.md#configuration-record-0x1000)
is on for `02`, off for `01`, unknown otherwise, including absent data.
Off does not establish whether the battery is charging.

No extra reads, control restrictions or HMS dependencies are introduced.
`raw_0x3050_hex` remains available for [comparison](../protocol/hms-codes.md#2027-01-02-maintenance-charge-comparison)
and never supplies a fallback.

### HMS records (proposal only)

- `hms_report_present` (HMS records present). On for a valid latest 0x66
  with one or more records, including unknown IDs and level zero. Expose
  all current IDs as hex strings and retain record details in diagnostics.
  Off with an empty list for a valid empty report. Never latch historical
  IDs. No problem device class or severity mapping until independently verified.

Evaluate HMS independently so concurrent alerts remain visible during
maintenance. Use unknown for missing or malformed reports.

## Deliberately omitted user surfaces

`Operation state` is not a device-reported state. The former entity inferred a
label from total input and output and was removed to avoid presenting an
integration guess as fact. Diagnostics retain only the objective values
`input_power_w`, `output_power_w`, and
`input_minus_output_w = input_power_w - output_power_w`.

`Refresh config` was a manual 0x60-read button. Configuration is already
synchronized during connection, by 0x62/config reports, and before writes when a
fresh snapshot is required. Do not re-add a duplicate manual refresh control
without a new user-visible need.

Do not expose an ambiguous generic charging-input entity whose name could be
mistaken for battery charging power; use the verified port-oriented AC input
entity.

Active English prose uses `off-peak`; entity keys, service fields, and enum
states use `off_peak`. Localized UI text uses the equivalent wording for each
language. Pre-public spellings are recorded only in the release history and are
not migration contracts.

## Model gating

Entity creation uses conservative model capability profiles. Runtime availability can further disable controls when the current mode does not support them.

Do not create a control just because a field can be parsed on one capture. Write safety, model support, and current runtime mode are separate questions.

## Auro scheduled-energy display

In a ready Auro session, the first `0x62` omitting `0x1018` starts a
25-second display grace period if the preceding configuration contained the
record. Entities retain the previous mode, switches and power setting while
tariff slots and device time zone follow the incoming report. Repeated
omissions do not restart the timer. A new decoded record takes effect
immediately. At expiry the entities publish their normal missing-record
states, even if no other notification arrives. Disconnect clears the grace
period. Writes and write verification continue to use the actual configuration
report. The display timer performs no Bluetooth operation.

## Auro and Mini controls

Auro's enabled-by-default **Recharging power** number (`charging_power`) accepts watts through
`number.set_value`. The device report supplies its minimum, maximum and
increment. The input box uses a 1 W UI step so that the exceptional maximum
can be entered. With the captured limits, valid settings are 200–1400 W in
100 W increments and 1440 W. Other inputs are rejected. The number exposes
`min`, `max` and `reported_step_w`. Optional diagnostic sensors
`charging_power_min`, `charging_power_max` and `charging_power_step` expose
these values separately. Off-peak charging power remains independently settable.

Individual USB switches, Auro's two SDC switches, **Low battery alarm**,
**AC output auto-restoration** and **AC recharging cable safety check** are disabled by default.
Mini retains its existing SDC switch for its single reported SDC port. AC
frequency has no entity. Missing or unrecognized energy records leave the
corresponding controls unavailable.

Auro supports both all-day buttons and the detailed `set_tariff_schedule`
action. A replacement period can include `price` per kWh on Auro. Omitting
it writes an unset price, while an explicit zero writes a configured price
of zero. Presets create periods with unset prices. Both forms accept the
optional pair `flat_rate_electricity_price` and `currency` (EUR or GBP).
Omitting both preserves the normal price and currency. Prices support four
fractional decimal places. Power 2000 rejects these Auro-only fields. Both all-day presets were verified by the operator.

### Experimental off-peak minimum override

The optional `off_peak_min_override_w` entry option accepts 0–600 W in 10 W
steps on Power 2000 and Auro. An absent option uses the reported range.
The number's standard `min` and the scheduled-energy service use the same
effective lower bound on the device's original step grid. `reported_power_w`
and `reported_min_w` expose the underlying report. Write history records
requests, acknowledgements and verification separately from telemetry.

Only an acknowledged low request can mask a subsequent midpoint. A different
setpoint (other than the target or midpoint), changed bounds, leaving scheduled
mode, or losing the session invalidates that interpretation. Disabling off-peak
charging preserves the held setpoint. While disabled, a repeated same-target
request does not trigger a resend due to elapsed time. Re-enabling charging
writes the newly requested or held target in the same record. While enabled,
a fresh explicit same-target request can resend after 300 seconds. Normal pre-write snapshot refresh and
verification still apply. No timer, tariff transition, or restart sends a
charging command on behalf of an earlier request.
