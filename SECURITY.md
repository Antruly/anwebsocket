# Security Policy

## Supported versions

Security fixes are provided for the latest state of `master` (and the default
branch of the repository's upstream). anwebsocket is pre-1.0; until the first
tagged release, fixes land on the default branch. Upgrade before reporting a
problem that may already have been resolved.

## Reporting a vulnerability

Do not disclose vulnerabilities in a public issue.

Use **Report a vulnerability** in the repository's **Security** tab to submit a
report privately, or contact the maintainer through the repository's listed
security contact. Include:

- the affected revision;
- operating system and architecture;
- the affected component (`handshake.anl`, `frame.anl`, `mask.anl`,
  `utf8val.anl`, `deflate.anl`, `conn.anl`, the FFI bridge or the test CLI);
- impact, the exact bytes as hex (plus handshake/extension options), and any
  suggested mitigation;
- whether the issue is a crash/hang, incorrect framing/UTF-8/close acceptance,
  an unmasking error, a decompression bound bypass, or a deviation from the
  documented RFC compliance rules.

Remove credentials, tokens, private paths, and unintended personal data from
logs and sample inputs.

The maintainer will acknowledge the report, assess its scope, and coordinate
remediation and disclosure timing with the reporter.

## Security boundary

anwebsocket is a sans-IO protocol library, not a server or sandbox.

- **Inputs are untrusted bytes.** Parsing must be memory-safe and terminate on
  adversarial, truncated or malformed WebSocket streams. The vector, Autobahn
  port, split-invariance and fuzz suites cover malformed headers, reserved bits
  and opcodes, bad lengths, fragmentation errors, invalid UTF-8, close payload
  errors and decompression failures.
- **The library does not perform I/O.** It does not open sockets, files or
  network connections, run an event loop, or manage timers. Callers feed bytes
  to `ws_recv` and transmit bytes returned by send/encode helpers or `ws_flush`.
- **Callers own buffers and lifecycle.** Event payload/reason strings are
  pinned zero-copy views of the input or of internal arena strings; AnLang
  strings are process-lifetime values, so views remain valid after the event is
  returned. Callers must drain events and free connections with `ws_conn_free`
  to release pinned references and deflate contexts.
- **Limits are the caller's responsibility.** `max_frame` and `max_message`
  are configurable; `max_message` also bounds permessage-deflate inflation
  output. The CLI harness and tests choose their own limits. Defaults are
  documented in `src/model.anl` (16 MiB frame, 64 MiB message).
- **Masking keys.** Client-side send helpers derive a deterministic mask key
  stream from `mask_seed`; this is useful for tests but is not cryptographically
  random. A real client should set `mask_seed` from a CSPRNG or use its own key
  management. A zero mask key is accepted on receive (RFC 6455 permits it; it
  provides no obfuscation).
- **Hashing and compression are delegated.** SHA-1 is computed by OpenSSL EVP
  and Base64 by `std.codec`; raw DEFLATE/INFLATE is provided by zlib through
  `ffi/anwebsocket_bridge.c`. No hash or compression algorithm is implemented
  in this repository. The bridge trusts the AnLang `bytes` handle layout
  `{data, len, cap}` and never reallocates AnLang-owned memory; malformed
  handle values are rejected with error returns.
- **Development references are not runtime dependencies.** uWebSockets and
  Autobahn|Testsuite checkouts are used only for benchmarking and as reference
  cases; they are not distributed here. See
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Generated binaries

A native binary built from these sources is an ordinary executable linked
against libc, libcrypto, zlib and the AnLang runtime. Treat it like any other
compiled program: review the source it came from, and do not run binaries from
untrusted sources. The test CLI is for testing and is not a hardened network
service.

## Cryptography notice

`src/crypto.anl` only wraps the bridge's OpenSSL SHA-1 call to derive the
RFC 6455 `Sec-WebSocket-Accept` header value, and `std.codec` Base64 for key
encoding/decoding. This is protocol framing, not general-purpose cryptography;
do not use these helpers as a security primitive beyond the handshake.
