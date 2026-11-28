# Changelog

## 0.2.0 (2026-11-28)

- **httpx instead of requests.** Every provider, Ollama included, sends through one shared
  `httpx.Client`. Runtime dependencies are now `httpx`, `pyyaml` and `jsonschema`.
- **`gatecheck.set_client(client)`** routes every provider call through your own httpx
  client (a proxy, custom TLS, or a recording client such as `kinescope.http_client()`).
  `set_client(None)` restores the default.
- **`gatecheck.complete(model_id, system, user, **options)`**, a public call to any
  registered provider that returns a `Completion`. `Completion` is exported from the
  package root.
- Retry and backoff behave as before.
- **Breaking:** HTTP errors are now httpx's (`httpx.HTTPStatusError`,
  `httpx.TransportError`), not `requests` exceptions.

## 0.1.1

- Support the current Claude models.
