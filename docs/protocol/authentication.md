# Authentication and pair keys

## Local pair key

The runtime authentication secret is a 32-character ASCII hexadecimal pair key. The integration normalizes it to lowercase after validation.

The pair key is stored in the Home Assistant config entry because it is required for future local BLE authentication. Protect the Home Assistant host and backups accordingly.

The integration does not provide a GUI, diagnostic, log, or payload-capture
surface for displaying the key. An administrator can recover a previously
stored key by inspecting `data.local_auth_key` in the matching
`dji_power_bt` entry inside `/config/.storage/core.config_entries`.
Inspection reveals the secret and must be performed privately and read-only;
never edit `.storage` manually or publish the result.

## Pair-key acquisition methods

For normal setup, choose **DJI account (experimental)**. The integration
retrieves the pair key automatically for the selected station.

If you cannot use account sign-in, choose one of these alternatives:

- **Existing DJI member token (advanced)** uses a token you already have
  to retrieve the key from DJI.
- **Enter a known pair key manually** accepts the station's 32-character
  hexadecimal key. For a previously configured station, see
  [Local pair key](#local-pair-key) for storage and recovery.

If setup reopens a previous form, select **Return to authentication method
selection** and submit the form to choose another method.

The account/member-token paths are setup conveniences only. Normal integration runtime must remain local BLE.

Account email, account password, CAPTCHA answer/ticket, and member token must not be persisted into the config entry. The private DJI endpoints may change without notice.

The account client stores its bundled request-signing key as Base85-encoded
bytes and restores the original ASCII string when the module is loaded. This
only obscures the literal in source; it is not encryption or a secrecy guarantee
and does not change request signatures.

Because those private endpoints are not a durable recovery contract, a user may
store an already acquired pair key in an encrypted password manager or secret
vault. Never store it in repository Markdown, issues, screenshots, unencrypted
captures, or public automation YAML.

## Last-resort recovery from owned-device traffic

**Confirmed protocol property; security-sensitive**

If cloud lookup is unavailable for a station you own, a last resort is
capturing and analyzing
the BLE authentication exchange in an Android Bluetooth HCI snoop log. Disable
mobile data and Wi-Fi, leave Bluetooth enabled, and connect with DJI Home while
recording; the second `0x6A` request contains the 32 ASCII hexadecimal key bytes.
Bug reports and HCI logs can also contain device identifiers, unrelated nearby
traffic, and other secrets. Inspect only authorized traffic, keep the files
private, and encrypt or delete them after recovery.

## Command 0x6A authentication

**Confirmed current implementation**

Authentication uses command set `0x5A`, command `0x6A`, in three requests: two session requests and one key-authentication request.

### Step 1: obtain session material

Send:

```text
cmd_id  = 0x6A
payload = 00
```

Send this request twice, validating each response: at least five payload bytes
and status byte 0 equal to zero. Use bytes 1..4 of the second response for
key authentication. Requests are sequential with distinct sequence numbers.

### Step 2: authenticate with the pair key

Build:

```text
01
+ session_response_payload[1:5]
+ 32 ASCII hex pair-key bytes
+ 00
```

Send that as another `0x6A` request. Authentication succeeds when the response payload is non-empty and response byte 0 is zero.

Only after this step does the manager set `state.authenticated = True`.

## October 9 Android sequence observation (analyzed 2026-10-12)

**Observed:** in one successful Mini session and two successful Power 2000
sessions, DJI Home requests session material twice before authenticating with
the pair key. Each reply provides different material; final authentication
uses the second reply and the same structural format as the integration.
All authentication responses indicate success.

**Unknown:** why the app repeats the session request. This is not evidence that
HA must repeat it: the supplied failed Mini attempts already authenticate
successfully and fail later during initial configuration. The integration now repeats it to follow the operator-selected app sequence,
not because repetition is proven necessary for authentication.

## Security requirements

- Never include command `0x6A` in safe payload capture.
- Never expose the pair key in diagnostics.
- Never expose a member token or account password in diagnostics or logs.
- Keep authentication payloads excluded even when adding more protocol-capture tooling.
- Redact other known device identifiers where diagnostics can expose them.

## Failure semantics

Authentication failures raise `DjiPowerAuthError` and cause connection setup to abort and clean up the current client. The outer connection loop handles retry/backoff.

Do not treat a successful GATT connection or notify subscription as authenticated readiness. The connection is ready only after authentication and initial configuration complete.
