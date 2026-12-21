bump: minor
When no instance can take a call, the client result carries a short `why` beside `outcome` and `free_at`, e.g. `busy: matt-flow 1/1 (max_parallel)`, `limit until 14:05` (UTC), or `no instance has tags matt-flow`. Selection builds it per instance from the existing reasons (health, limit, busy, reserved) and hard filters; `free_at` and the wait timing are unchanged.
