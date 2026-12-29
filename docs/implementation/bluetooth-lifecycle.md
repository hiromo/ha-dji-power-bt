# Bluetooth lifecycle implementation

## State progression

Normal setup is:

```text
idle -> connecting/resolving -> GATT connected -> C305 notification subscription
 -> two 0x6A session requests -> key authentication
 -> initial_config: one 61-byte GET, two 0x1001 GETs, two 0x1004 GETs
 -> ready: publish latest buffered state
```

Initialization proceeds after authentication without waiting for the first report or telemetry notification. See [ADR 0008](../decisions/0008-follow-observed-app-initialization.md).
All five GETs are sequential and retain ordinary request/write deadlines.
No extra 0x63 initialization write is sent.

`connected` means an active GATT client has been adopted. `authenticated` means
0x6A authentication succeeded. `ready` means authentication and all five initial
reads completed. Ordinary settings require all three plus BLE enabled; requests
made before readiness fail instead of being queued for later execution.

Notifications continue to update internal state and liveness during setup.
Qualifying 0x62 reports retain best-effort ACKs with bounded GATT deadlines,
regardless of readiness. Missing reports do not abort setup. Authentication/read
failures and disconnects still use the existing cleanup/backoff path.

Initial telemetry/configuration does not publish to ordinary HA entities, which
remain unavailable and hide device-derived attributes. Firmware registry sync
is deferred until ready. The ready transition publishes the latest retained
state. Connection failure/disconnect notifications and diagnostic connectivity
remain enabled. This prevents partially initialized state from triggering
ordinary entity automations; the manager also rejects direct setting services.

## Persistent client ownership

The active Bleak client is `_client`. After an unexpected disconnect callback, the same object is moved temporarily to `_retired_client` so backend cleanup can complete without confusing it with a newly connected client.

Each enabled and reachable config entry keeps one persistent GATT connection
and therefore consumes one connection slot on the local adapter or ESPHome
Bluetooth Proxy. DJI Power accepts only one BLE central at a time, so DJI Home
must release its Bluetooth connection before this integration can connect to
the same station. DJI Home access over Wi-Fi or the DJI cloud does not occupy
the station's BLE connection and can continue concurrently. Adapter and proxy
capacity planning must include one slot for every simultaneously enabled DJI
Power entry plus other connected BLE devices.

Expected-disconnect bookkeeping uses weak references. The bookkeeping table must not be an owner that keeps a dead Bleak client alive.

A callback is considered expected only when the stored weak reference resolves to the same client object by identity.

Dead weak-reference records are removed when lifecycle diagnostics are read and
on the next disconnect operation. The 300-second age limit is intentionally
applied only during a disconnect operation; reading diagnostics must not expire
a still-live expected callback record early. Diagnostics expose the remaining
count as `expected_disconnect_client_count`.

## Unexpected disconnect sequence

On an unexpected callback for the active client:

1. clear active client ownership;
2. retain the disconnected object as the retired client;
3. set `connected = False` and `authenticated = False`;
4. record `last_disconnect_reason = unexpected_disconnect`;
5. fail pending requests;
6. cancel write verification, 0x62 ACK tasks, and telemetry publication timers;
7. reset protocol reassembly/cache freshness;
8. clear the cached BLE device;
9. arm a 5-second settle delay;
10. require a **fresh connectable advertisement received after the disconnect** before reconnecting.

## Waiting for a powered-off station

An unexpected disconnect sets the freshness boundary at the disconnect
callback. A response timeout during authentication sets a new boundary
after setup cleanup and discards the resolved device. The ordinary setup
failure still advances backoff once. An initial configuration timeout or
an explicit authentication rejection alone does not trigger this rule.

On HA with callback registration, the runner checks the most recent
connectable observation after settle/backoff. It must match the exact
address, be strictly newer than the boundary and be at most 60 seconds old.
If none qualifies, clear stale history where supported and subscribe once
in PASSIVE mode with the same checks, including on replay. The manager
waits until a qualifying observation or cancellation. Absence alone consumes
no retry budget, increments no failure counters and creates no periodic
warnings. The callback only resolves a future. The runner unsubscribes in
either case. Disabling BLE or unloading cancels the runner before teardown.

If at least 60 seconds separate the boundary and the accepted advertisement,
allow five seconds from that observation for startup. Time already elapsed
counts toward the grace period. The gate stays armed through this delay.
Neither the wait nor the delay holds the domain connection-operation lock.
The interval is a proxy for absence. It cannot identify the actual power
state or distinguish manual and automatic shutdown.

Normal discovery first uses HA's current connectable device for the exact
address. If absent, it awaits `async_process_advertisements` for the configured
scan timeout capped at 15 seconds, retaining the existing one-shot cached-device
fallback. Supported HA versions use event-driven waiting; the one-second poll
remains only as a compatibility fallback when that API is unavailable.
When normal discovery exhausts these options, the same passive wait starts
with the beginning of discovery as its boundary. This covers HA startup
with the station off. A missing scanner still follows ordinary error handling.
Gated discovery cannot use the manager's cached fallback. Older stacks
without callback registration retain the previous bounded discovery and
retry path (60 seconds with `async_process_advertisements`).

Address-only waits remain PASSIVE. They do not require scan-response fields.
ACTIVE requests an additional active sweep on supported HA scanners; it is not
a DJI authentication, reset, or reconnection command. Do not enable it merely
because the eventual GATT connection is active.

The obsolete `ble_device_callback` argument is not passed to the connector:
version 4.7.0 accepts it but never invokes it. Each outer connection attempt
resolves its device before calling the connector; the limited internal retry
loop does not call an integration-supplied device resolver.

This gate exists because reconnecting with a BLEDevice cached before the disconnect previously reproduced unstable backend/client ownership behavior.

## Reconnect backoff

Outer reconnect delays are:

```text
10 s, 20 s, 30 s, 60 s (repeat 60 s on subsequent failures)
```

The outer runner has no attempt limit while BLE is enabled and the integration
is running. These are delays after failure/cleanup, not fixed intervals between
attempt starts; discovery, setup, and lock waits add elapsed time.

`establish_connection()` receives `max_attempts=2`. The dependency may handle
transient errors with a separate retry budget, so this is not a strict bound
of two low-level connection attempts.

Ready immediately clears the setup failure count and last setup retry delay.
The runner resets backoff progression only after 60 continuous seconds in
ready. Setup time and time spent on earlier links do not count. The runner
uses the monotonic disconnect callback time even if it wakes later.

Setup failures, failed health checks and unexpected drops before 60 seconds
share the same delay sequence. For a short-lived link the delay runs from
the drop, overlapping retired-client cleanup and the mandatory 5-second
post-cleanup settle period. Both deadlines must pass before waiting for a
fresh advertisement. A drop after at least 60 seconds in ready uses the
ordinary settle period alone. The next failed attempt then waits 10 seconds.

## Connection-operation lock

Connection setup/teardown operations across all DJI Power managers share a domain-wide lock. This protects finite adapter/proxy GATT capacity and avoids overlapping connect/disconnect controller transitions.

The lock is **not** a global serialization point for normal realtime traffic or every write.

Diagnostics record waiters, current holder, and per-attempt lock timings.

## Notify subscription retry

If initial `start_notify(C305)` fails or times out, setup performs a limited recovery:

1. best-effort clear GATT/service cache if supported;
2. force cleanup of the client;
3. establish one replacement client;
4. retry notification subscription.

Do not turn this into an unbounded local retry loop; the outer manager loop owns long-term retry/backoff.

## Stale backend cleanup

After repeated connection failures, the manager may call `close_stale_connections_by_address()` as best-effort recovery. It does not run on every failure.

This is backend cleanup, not evidence that a Home Assistant/ESPHome Proxy connection slot is actually leaked. Use Proxy diagnostics and client lifecycle diagnostics to distinguish the cases.

## Setup-abort bookkeeping rule

If an unexpected callback has already moved a setup client into `_retired_client`, a later setup-abort cleanup must still force backend cleanup but must **not** register another expected callback for that same client. A second callback is optional and waiting for it previously left stale expected-disconnect records.

For a still-live setup client whose intentional disconnect is initiated by setup abort, expected callback tracking remains appropriate.

## Notify watchdog

The manager tracks the monotonic time of the last notification. Current watchdog threshold is 30 seconds. A ready connection with no notifications beyond the threshold is treated as unhealthy and should flow through the connection recovery path.

For recovery counters, client ownership after cleanup, and failure categories, see [connection diagnostics](connection-diagnostics.md).

## Real-world validated behavior

Before the December 29 recovery changes, a Power 1000 Mini recovered
automatically through settle -> fresh advertisement -> GATT -> authentication
-> initial config -> ready, with no retained expected/retired clients afterward.
The continuous subscription, authentication timeout gate and reappearance
grace have simulated lifecycle coverage. Hardware validation remains pending.

Simultaneous persistent connections to multiple DJI Power stations have also
been validated with real hardware. The shared domain lock serializes only
controller-heavy connection setup and teardown; independent per-device
telemetry continues concurrently after connection.

In September 2026, Power 2000 repeatedly disconnected about eight seconds
after authentication during the initial configuration read. The first
disconnect was outside the recorded history.

**Operator observation:** Connection stability improved substantially after
the October 2026 ESPHome Bluetooth Proxy update. The operator attributes
much of the earlier reconnect difficulty to factors outside the integration.
Rare Mini reconnect failures still occur. The available traces do not
identify the cause of those remaining failures.
