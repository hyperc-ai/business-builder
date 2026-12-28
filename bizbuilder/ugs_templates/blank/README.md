# My API

A small HTTP API for my group, run in my HyperC Business Builder and called through HyperC's group proxy.

- `GET /hello` — says hello to you.
- `GET /note`, `PUT /note {"note": "…"}` — your own note (nobody else sees it).

Calls are free. Each call tells this service your account number and @username (and your verified e-mail when the
service asks for it) — nothing else.

The owner may limit calls per person and per day (answer `429` with `Retry-After` and `{"error": "limit", …}` when a
limit is used up) or pause the service (`503`).
