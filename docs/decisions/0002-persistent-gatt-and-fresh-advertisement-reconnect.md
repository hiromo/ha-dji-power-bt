# ADR 0002: Persistent GATT with fresh-advertisement reconnect gating

## Status

Accepted.

## Context

Early implementations could become unstable after one DJI Power device was intentionally powered off while multiple devices shared an ESPHome Bluetooth Proxy. Reusing pre-disconnect BLE device/client state and overlapping backend lifecycle transitions produced repeated reconnect failures and confusing expected-disconnect bookkeeping.

## Decision

- Keep one persistent GATT connection per enabled DJI Power entry.
- Serialize DJI Power connect/disconnect controller operations through a shared domain lock.
- After an unexpected disconnect, retain the old client temporarily as a retired client for cleanup.
- Wait 5 seconds before reconnecting.
- Discard the pre-disconnect BLEDevice and require a fresh connectable advertisement received after the disconnect.
- Keep one passive advertisement subscription until reappearance or cancellation.
  Only the compatibility path without callback registration uses bounded waits.
- Pass `max_attempts=2` to `establish_connection()`; the dependency may apply a separate transient-error retry budget.
- Use outer backoff `10/20/30/60` seconds, repeating 60 seconds without an attempt limit while BLE remains enabled and the manager is running. Reset progression after 60 continuous seconds in ready so brief successful reconnects cannot restart the sequence.
- Track expected disconnect callbacks by weak reference and object identity.
- Do not register a second expected callback when setup-abort cleanup runs after the unexpected callback already retired the same client.

## Consequences

Reconnect can be slower than an aggressive tight retry loop, but lifecycle ownership is clearer and real-device recovery has been more reliable. Do not remove these steps as generic cleanup without equivalent field evidence and regression tests.

## Backoff revision (2026-10-13)

By operator decision, replace the previous 300-second cap with 60 seconds to
reduce idle recovery latency. Retain fresh-advertisement gating, the 5-second
settle delay, retired-client cleanup, bounded disconnect calls, and shared
connection locking. Exact controller resource-release state need not be known
before a retry; failed attempts return through existing cleanup and backoff.
This is a retry-policy choice, not proof of improved real-device recovery.

## Recovery after extended absence (2026-12-29)

**Observed** in Power 2000 logs on December 29 (JST). After the 13:58
disconnect the manager repeatedly expired its 60-second wait and slept for
another 60 seconds. At 20:49 authentication timed out. Subsequent connection
failures showed advertisement ages of 111 and 212 seconds. The cause of the
missing response and lack of new observations is unknown.

Keep the existing runner as the sole connection owner. A passive callback
completes one wait without reloading the entry or starting a concurrent
connection. Preserve the settle delay and retry deadlines. Accept recent
observations from those delays only if newer than the gate. After an
authentication response timeout, start a new gate at setup cleanup completion.

**Hypothesis**. A station returning after a long absence may advertise before
it can answer session requests. Use 60 seconds as the absence threshold and
allow five seconds from reappearance before GATT setup. These are integration
policy values. Their effect on hardware recovery remains unverified.
