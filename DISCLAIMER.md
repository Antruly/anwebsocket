# Disclaimer

## Responsible use

anwebsocket is a WebSocket (RFC 6455) sans-IO protocol library for lawful
software development: building servers, clients, proxies, gateways, test
harnesses and protocol tooling you own or are authorised to work on.

The project does not support and will not help with:

- building malware or tooling whose purpose is to attack, deceive, or degrade
  another system;
- bypassing authentication, access controls, or transport security on systems
  you do not control;
- using the library to attack third-party services;
- violating the licences of development references (uWebSockets,
  Autobahn|Testsuite, OpenSSL, zlib) or other libraries you use.

## User responsibility

You decide what bytes you parse and what you do with the resulting events and
frames. anwebsocket handles protocol framing, masking, UTF-8 validation, close
handling and optional permessage-deflate, but it does not enforce application
policy, authentication, origin policy, rate limits, connection limits,
timeouts or socket lifecycle. Callers should bound `max_frame` and
`max_message`, handle `ev_error`, and treat library output as one component of
a complete WebSocket implementation.

The project is pre-1.0. It is tested on Linux (`x86_64`) with the toolchain
described in the README, but it is not audited for every platform, ABI, or
workload. Do not rely on it for safety-critical or regulated deployments
without your own review and validation.

## Benchmarks and claims

Benchmark numbers in `docs/BENCHMARKS.md` are measured on one machine with
specific compiler/toolchain versions, harnesses and workload definitions. They
describe that measurement, not a guarantee for every workload. Where requested
performance targets are not reached, the remaining gap and bottleneck evidence
are documented rather than hidden by changing the benchmark methodology.

## No warranty

The software is provided under the [MIT License](LICENSE), without warranty of
any kind. See the licence for the full terms.
