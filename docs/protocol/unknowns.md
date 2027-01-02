# Protocol unknowns and investigation backlog

This file records unresolved observations so future agents do not convert guesses into implementation facts.

## DUM transport version vs application/product revision

### DUM frame version

**Confirmed structural field; observed value 1**

`DumlFrame.version = raw[2] >> 2` is the 6-bit version portion of the packed DUM frame length/version word. The current builder emits version 1.

The integration currently does not aggregate this value in diagnostics. A useful future diagnostic would record the set/count of transport versions seen.

### 0x1000 bytes 4..6

**Observed; hypothesis: product/platform revision tuple**

Current examples:

```text
Power 2000      13 01 01
Power 1000 Mini 10 01 01
```

**Observed additional sample (2026-09-26):** Power 2000 with one expansion
battery reports `13 01 02`, still on station firmware `01.00.1500`.
This weakens an exclusively model-static interpretation of the whole tuple.
**Hypothesis:** byte 6 may reflect attached modules or configuration; a
same-station detach/reattach comparison is needed before calling it a count.

**Observed (2026-12-21)** with one expansion row and the same station firmware,
the tuple was `13 01 01`. The two single-pack observations weaken the
hypothesis that byte 6 is simply the number of connected battery units.

Do not call them a protocol version yet.

Best experiment: compare the same physical model before and after firmware updates, and compare additional units/models. If bytes 4..6 remain model-stable while firmware strings change, product/platform identity becomes more likely. If they change with protocol-affecting firmware, schema/revision becomes more likely.

### 0x1000 other candidates

Observed Power 2000 and Power 1000 Mini values contain additional fields around:

- bytes 0..3: printable two-character-looking value plus NULs; possible region/product channel/variant;
- bytes 40..43: model-dependent integer-like value; appears more like a rating/capacity than a version;
- bytes 44..46: model-dependent unknown;
- bytes 47..50: currently common integer-like value in compared units.

Keep these raw/diagnostic until multi-model evidence exists.

### 0x1000 byte 52

The [January observations](model-differences.md#maintenance-comparison-across-models-2027-01-02)
show a change on the same Power 2000, weakening the static family-flag
hypothesis. **Inferred:** maintenance active (`02`) or inactive (`01`).
Compare both transitions with ordinary charging, idle and low-SoC recovery
on each model. Meaning on Mini and other models remains **Unknown**.

## 0x100C trailing byte

**Observed model difference**

Current examples have differed at the trailing byte:

```text
Power 2000      ... 00
Power 1000 Mini ... 01
Power Auro 2000 Elite ... 01
```

Byte 12 stayed constant per device across both [timeout patterns](packet-format.md#timeout-settings-0x100c)
on 2027-01-02. Later that day the operator changed temperature units twice
on each device. **Confirmed** only byte 12 changed in the 13-byte value
during those six writes. The operator confirmed selecting Fahrenheit then
Celsius on each model. All three read back `02` then `01`, respectively.
**Unknown** meaning of `00`.
Power 2000 retained `00` through the first three timeout edits, then
changed to `02` and `01`. Preserve the original byte on timeout edits.

## Returned configuration-key set

Power 2000 and Mini return different subsets of the requested keys. Presence alone does not establish that a setting is writable. The effect of GET timing on reconnect failures remains unknown. See [startup decisions](../decisions/0008-follow-observed-app-initialization.md).

## Unresolved Mini keys

Current Power 1000 Mini captures may include `0x101B`, `0x1022`, and `0x1023`. Their meanings are unresolved. Preserve payloads diagnostically where safe and do not expose user controls without targeted captures.

## Power 1000 Mini SDC control direction

The Power 1000 Mini 0x100D SDC1 record changes with DJI Home's `SDC` control,
so it is a confirmed controllable interface record. It is not yet confirmed
whether disabling that record also stops SDC input. Do not narrow the protocol
meaning to an output-only switch without a controlled input-side capture.

## Unresolved Power 2000 key 0x1019

Present in current Power 2000 config responses, absent in current Mini responses. Meaning unresolved.

**Observed (2026-12-21)** the 20-byte value contained four 0x101A rows,
one byte each, with values 2, 3, 4 and 5. **Hypothesis** these enumerate
interface types (AC outlet, USB-A, USB-C, SDC). No per-port index or
separate state byte is visible. Auro reported values 2 through 7 with an
empty 0x1001 and no type 6 or 7 switch rows. This list alone does not
identify switchable ports. A pack-free Power 2000 comparison is still needed.

## Detailed 0x1016 tariff-table write limits

The all-day two-record `0x1016` write shape is capture-confirmed. Detailed
weekday and time fields are readable as ten-byte `0x1017` records, and their
positions align with the confirmed nested `0x0016` all-day write records. Using
those same positions for arbitrary detailed writes is currently **Inferred**.

The following remain unconfirmed across Power 2000 firmware versions:

- the maximum record count accepted by the station and DJI Home;
- whether the station reorders or coalesces equivalent records;
- whether gaps are accepted consistently;
- whether any valid DJI Home schedule uses nonzero reserved bytes;
- whether same-kind overlaps are accepted or normalized.

The integration rejects all overlaps, equal start/end times, nonzero reserved
bytes, and sub-minute input. It limits writes to 64 records so the DUM frame
remains within its transport length, but this is not evidence that the device
accepts 64 records. Capture DJI Home writes for mixed rates, weekday masks,
overnight periods, and the app's maximum record count before promoting the
detailed writer to Confirmed.

## 0x1018 candidate power fields

**Observed** in a publicly shared Power 2000 capture
on firmware `01.00.1500`. Each row lists three little-endian 32-bit words
at decimal offsets from the start of the `0x1018` value.

| Offsets | Observed values | Interpretation in order |
|---|---|---|
| 4, 8, 12 | 2300, 600, 2300 | **Confirmed** scheduled charging maximum, minimum and setting (W) |
| 18, 22, 26 | 2300, 600, 1500 | **Hypothesis** time-of-use (TOU) charging maximum, minimum and setting (W) |
| 30, 34, 38 | 800, 10, 600 | **Hypothesis** grid-tied TOU discharge maximum, minimum and setting (W) |

The repeated layout suggests that offset 34 (`0x22`, bytes `0a 00 00 00`)
could represent a 10 W discharge minimum. The capture varied modes only.
Its numerical match with the scheduled charging step does not establish a
shared meaning. The tail word at offset 81 (`0x51`) remains **Unknown**.

Compare DJI Home captures while varying each TOU setpoint independently.
Check whether offsets 26 and 38 follow the respective settings and whether
offset 34 tracks the app's discharge minimum across units with different limits.
Preserve these candidate bytes on writes. Do not assume the same layout on Auro.

## Battery status and high-temperature charging inhibit

`battery_status_code`, raw `0x3010`, `0x3020`, and `0x3050` are retained because a Power 1000 Mini can stop charging at high temperature while continuing bypass/output behavior.

The exact charging-inhibit code/field is not yet confirmed. Do not expose a semantic `charging_allowed` or `inhibit_reason` entity until paired captures show the transition.

### Power 2000 `0x3020[4]` and `0x3050[6]`

**Observed correlation; meaning unresolved**

Two Power 2000 firmware `01.00.1500` snapshots from the same ultralow-SoC
recovery cycle differed as follows:

| Snapshot | SoC | Power flow | DJI Home state | `0x3020[4]` | raw `0x3050` |
|---|---:|---|---|---:|---|
| 03:12:58 | 5% | 1,397 W input / 239 W output | Energy Saver unavailable; protective AC charge | `01` | `02 01 02 02 00 00 02` |
| 03:19:05 | 10% | 0 W input / 335 W output | banner cleared; peak-period discharge | `02` | `02 01 02 02 00 00 00` |

Only `0x3020`, power record `0x3030`, and `0x3050` changed among the top-level
0x61 records. `0x3010` remained all zero. The two available states change three
conditions together: app-banner visibility, AC/protective charging, and power
direction. They therefore cannot distinguish these candidate interpretations:

- `0x3020[4]`: generic battery operating status, possibly charging versus
  discharging;
- `0x3050[6] == 0x02`: generic AC-charge state;
- `0x3050[6] == 0x02`: protective-charge or low-SoC-recovery state;
- one or both fields participate, together with SoC/mode, in DJI Home's
  Energy Saver-unavailable display logic.

Current field experience reports that Energy Saver unavailable, AC charging,
and protective charging have occurred together, not independently. The banner
has so far been observed during periodic full-charge maintenance (about once
per five full charges) and during ultralow-SoC forced recovery to
`discharge limit + 10%`. This is reported experience, not proof that no other
case exists.

Recommended discriminating captures:

1. ordinary off-peak or manually initiated AC charging without the banner;
2. periodic full-charge maintenance with the banner and synchronized start/end transitions;
3. ultralow-SoC recovery below and above `discharge limit + 5%`;
4. one-second 0x61 snapshots immediately before and after the banner clears,
   ideally while holding power direction constant;
5. bypass operation below the forced-bypass threshold before active protective
   charging begins.

Do not expose these bytes as a charging, protective-charge, or Energy Saver
entity until at least one such comparison separates the currently coupled
states.

### Maintenance-charge candidate `0x3050[6] = 0x05`

**Observed (2026-09-26):** the operator-provided Power 2000 maintenance-charge
diagnostic reports `0x3050 = 02 01 02 02 00 00 05`, `0x3020[4] = 1`, 70% SoC,
and 1,500 W AC input. Nearby DJI Home imagery explicitly says maintenance
charging to 100%. The latest 0x66 is empty; its retained history contains only
one nonempty ID, `0x28000023`, before a reception gap. No new maintenance HMS
ID was found. See the [analysis and appendable code catalog](hms-codes.md).

**Observed (2027-01-02):** [two additional pairs](hms-codes.md#2027-01-02-maintenance-charge-comparison)
show `05` with the banner, including a Power 2000 with all-zero 0x3010.
The earlier 0x3010 difference below applies to September only. The meaning
of Power 2000 HMS `0x28000007` seen earlier that morning is **Unknown**.

Keep `0x3050[6]` diagnostic-only. Compare it with `0x1000[52]` and the app
at each transition, especially when the two fields disagree.

**Hypothesis:** offset 6 value `05` represents a maintenance-charge state or
reason, distinct from the earlier low-SoC protective-charge value `02`.
The enum/bitfield interpretation, accessory influence, and transition timing
remain **Unknown**. The current `0x3010` also differs from the earlier all-zero
sample and contains identifier-like data, so the comparison is not controlled.
Capture ordinary charging and maintenance start/end on the same configuration
before assigning a semantic label or using this byte for availability/control.

## Power 2000 station and expansion-battery fields

### Standby investigation (2026-12-21)

**Observed** the latest 0x62 contained one 0x100F in 0x1001, empty 0x1004,
0x100A and 0x100B, and a 13-byte 0x100C with three little-endian u32
values 1800, 60, 1800 and final byte 0. Both 0x1007 and 0x1009 match
a publicly available configuration sample
without a 0x1001 row. This does not establish the physical setup for that sample.
The latest 0x60 was a targeted 0x1004 response. The initial broad response
was unavailable. No complete inventory of readable settings can be inferred.

**Observed** the operator matched the [device, screen and AC timeouts](packet-format.md#power-2000-timeouts-0x100c)
of 30, 1 and 30 minutes to DJI Home.
**Unknown** whether the station starts its idle timer with a pack attached.
The two pack records both end in 1. Neither establishes a sleep control.

**Observed by the operator** with AC input connected and the battery below
full, disabling Energy Saver initiates charging. This invalidates a zero-input
comparison. For an AC-connected comparison keep the same non-charging schedule
and verify actual input and output throughout. To isolate Energy Saver, disconnect
AC input in both runs, disable AC output and verify zero external input/output.
Keep pack configuration, SoC, temperature and firmware comparable. Observe
beyond the device timeout. Record shutdown separately from screen blanking
or BLE loss. Test pack presence separately with the same energy settings.
Compare the initial broad 0x60 and successive 0x62 records locally, omitting
identifiers. A change with load alone cannot establish a writable setting.

### SDC switch discovery

**Hypothesis**
Rule 11 plus unique type 5 rows with state 1 or 2 may indicate individual
SDC control in DJI Home. Compare `state.sdc_diagnostics` across separate
sessions with and without the pack on the same firmware, alongside the
controls shown in DJI Home. The effect on standby consumption is **Unknown**.

### Pack measurements

The [single-accessory conclusions](telemetry.md#power-2000-with-one-power-expansion-battery-2000)
distinguish combined SoC from the **Inferred** station-only
`soc_duplicate_percent_candidate`. Accessory SN and firmware app-label
correspondence is **Observed**; see the
[0x100F layout](packet-format.md#power-2000-accessory-table-0x1001--0x100f).
Cross-device field widths, capacity scaling, and behavior across updates
still need comparative evidence.

Remaining **Unknowns** and discriminating experiments:

- Compare synchronized app readings and 0x61/0x62 fields while the two SoCs
  diverge/change to verify station/accessory mappings and scaling. Retain only
  non-identifying protocol conclusions in the repository.
- Compare the same station with zero/one/multiple expansion batteries to
  establish `0x3020[11]` count scope, `0x1000[6]`, 0x100F leading-byte meaning,
  record repetition, ordering, and stable identity. A value of 1 with one
  accessory does not alone prove an accessory count.
- Cross-check the December firmware string and cycle candidate independently.
  September's software-version-error sample alone cannot establish normal behavior.
- Establish aggregate-SoC weighting/rounding and per-record update cadence;
  equal nominal capacity and nonsynchronous screenshots do not prove a formula.
- Determine whether accessory power appears in SDC records in other states;
  absence of a leaf must not be interpreted as accessory disconnection.

The existing diagnostic field names are retained for compatibility. These
observations do not authorize new controls or writes to the accessory table.

## HMS alarm 0x28000023: displayed meaning observed

DJI Home explicitly identifies `28000023` as an SDC-connected accessory
software-version error; the matching HMS ID is documented in
[telemetry.md](telemetry.md#observed-hms-code-0x28000023).
The displayed meaning is no longer unresolved. The exact version comparison,
affected accessory range, severity, and clearance after a firmware update
remain **Unknown**; a before/after-update capture is needed.

## HMS alarm 0x28000037

**Observed; meaning unresolved**

Power 1000 Mini emitted alarm `0x28000037`, sensor index 3, report level 0 during one high-load appliance run. The alarm appeared and disappeared in several intervals.

A later runtime at about 981 W battery discharge and 48.0 C battery temperature, with the DJI app temperature indicator red, produced no HMS alarm and only empty 0x66 bodies.

This rules against a simple mapping such as "battery temperature is high" or "load is near 1000 W". Candidate triggers include another internal sensor, thermal duration, inverter temperature, charging/bypass state, SoC, or a compound condition.

Recommended experiment: correlate exact 0x66 transitions with input power, output power, SoC, battery temperature, AC-input presence, bypass/discharge state, and app-visible warnings during repeatable appliance cycles.

## Power 2000 HMS alarm 0x28000038

**Observed structure and timing; meaning unresolved**

A Power 2000 firmware `01.00.1500` diagnostic history recorded:

```text
alarm_id     = 0x28000038
sensor_index = 3
report_level = 0
reserved     = 0
first seen   = 2026-08-28 03:07:16 +09:00
last seen    = 2026-08-28 03:12:42 +09:00
occurrences  = 324
```

The timestamp-independent 0x66 body was empty through 03:07:15, contained this
single record for about 5 minutes 26 seconds, and was empty again from 03:12:43
through at least 03:19:05. The following paired observations constrain its
meaning:

- at 03:12:45, three seconds after the alarm cleared, DJI Home showed 5% SoC,
  active AC charging, and Energy Saver unavailable;
- at 03:12:58, diagnostics still showed 5% SoC, 1,397 W input, 239 W output,
  `battery_status_code = 1`, and `0x3050[6] = 0x02`;
- at 03:19:05, diagnostics showed 10% SoC, 0 W input, 335 W output,
  `battery_status_code = 2`, and `0x3050[6] = 0x00`; the app banner had cleared
  and peak-period battery discharge had resumed;
- no additional HMS pattern transition occurred during the 5%-to-10% charge or
  at the return to discharge;
- Home Assistant write history was empty, and shared 0x62 configuration values
  were byte-identical between the 03:11 and 03:16 reports.

**Reported field context**

The operator recalls SoC near 3% around the beginning of the alarm interval.
Power 2000 has also been observed to lose battery SoC slowly during extended
forced bypass at very low SoC. Neither the first-alarm SoC nor the instant that
AC protective charging began was retained alongside the HMS transition, so
these details are not capture-confirmed in this sequence.

**Leading inference**

`0x28000038` may identify an ultralow-SoC or low-cell-voltage recovery phase
between roughly 3% and the normal forced-bypass threshold of
`discharge limit + 5%`. It does not appear to identify the whole protective
charge or the whole Energy Saver-unavailable interval, because both continued
after the alarm cleared and until the reported SoC reached
`discharge limit + 10%`.

Competing hypotheses include a low-cell-voltage condition, a gentle/precharge
phase, a dwell timer before higher-power recovery, or another internal BMS
condition that happens to clear near reported 5% SoC.

Recommended experiment: reproduce the cycle while retaining synchronized
one-second SoC, input/output power, `0x3020`, `0x3050`, 0x66 transitions, and
DJI Home banner state. The key discriminator is whether AC input rises when the
alarm first appears, before it appears, or only when it clears. Repeat with a
nonzero discharge limit to test whether the alarm-clear and charge-release
thresholds shift to `limit + 5%` and `limit + 10%`.

## Report-level semantics

0x66 `report_level` values are parsed structurally but not semantically mapped. Do not equate level 0 with warning/information without comparative evidence.

## Uncertain reverse power directions

`ac_inlet_output_power_w` and `ac_outlet_input_power_w` are structurally decoded but their real-world semantics are not sufficiently confirmed for normal Home Assistant entities. Keep them diagnostic-only.

## How to close an unknown

When resolving an item:

1. preserve before/after raw captures;
2. identify a controlled physical state change;
3. reproduce on the same model at least twice when practical;
4. compare another model/firmware if claiming universality;
5. add parser/builder behavior tests;
6. move the confirmed meaning to the appropriate protocol document;
7. leave a short note here describing what evidence resolved it.

## Auro tariff and charging-power follow-up

The operator verified both all-day presets. The November 25 BLE trial
verified both separate and combined writes of normal price/currency and priced
periods by ACK, fresh periodic reports and Wi-Fi app display. See
[commands](commands.md#auro-configuration-writes) and
[wire format](packet-format.md#auro-energy-and-tariff-records). Bounds,
other currency codes, atomicity on partial failure and persistence after cycling station
power remain unverified. **Observed:** in the Bluetooth-only app session the
daily times remained visible, while the prices showed as unconfigured and
the currency was blank. The operator reported a server error roughly 30
seconds after opening the screen. The Wi-Fi view showed prices and currency.
**Unknown:** the cause of the app error and its own Save command sequence. The low/fast reference
values in 0x1026 are inferred and are preserved unchanged.
