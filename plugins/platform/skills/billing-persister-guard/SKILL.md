---
name: billing-persister-guard
description: Triggers when writing, modifying, or reviewing code that persists billing records through `Persister` in cost/cost/billing/shared/persistence.py (including its callers in cost/cost/billing/shared/processing.py and cost/cost/billing/dimension_precomputation/). Encodes the batching, flush, dedup, and stamping invariants that keep callers from silently dropping or duplicating billing data.
---

# Persistence Guard

You are about to write, modify, or review code that reaches MongoDB through
`cost.billing.shared.persistence.Persister`. The contract is subtle: it's a
context-managed write-batcher with six independent batchers, in-memory dedup
sets that silently reset at scale, and stamping that can fan one input
identity out to many output hashes. Each of the invariants below corresponds
to a shipped bug. Do not invent new shortcuts.

## When this skill applies

- Editing `cost/cost/billing/shared/persistence.py` or `cost/cost/billing/shared/processing.py`.
- Editing anything under `cost/cost/billing/dimension_precomputation/`.
- Adding or reviewing a caller that imports `from cost.billing.shared import persistence`.
- Reviewing a PR that touches the billing write path, stamping, or reprocess.

If you are only reading, this skill is not required — none of the failure
modes below affect read-only queries.

## The contract

### 1. Lifecycle

- **Always instantiate inside a `with` block.** `__exit__` is the only guaranteed
 path that flushes pending buffers *and* exits all six batchers (L1, L1_SLIM,
 L2, summary, extras, tags). A bare `p = persistence.Persister(...)` leaks writes
 on exception and on silent early-return.

### 2. Flush control

- `add_entries` / `add_flat_entries` auto-flush when the pending count exceeds
 `Persister.MAX_PENDING` (5000) — unless you passed `skip_flush=True`.
- `skip_flush=True` is a **borrow, not a gift**. If you pass it, you own an
 explicit `flush()` before the logical batch ends. Skipping the final flush
 drops every pending write queued behind the borrow. Reprocess paths that
 batch multiple `add_flat_entries(..., skip_flush=True)` calls and forget
 the terminal flush silently lose every pending write — observed at scale
 in production (ADO 122312); always end the logical batch with an explicit
 `flush()`.
- **Reads after writes need `flush_batchers(level=…)`.** `find_records`,
 `stream_records`, and `get_identities` see only flushed state. If you just
 wrote in the same scope and now want to read it back, flush first.

### 3. Stamping and identity

- `add_entries` and `add_flat_entries` both return
 `tuple[ObjectId, list[bytes]]`. The second element is a **list** of
 post-stamp hashes, not a single hash. One pre-stamp identity can expand
 to many post-stamp identities via tags splits and dimension convergence.
- **Cross-batch convergence (reprocess paths only):** when a stamped hash
 you already flushed reappears in a later batch, re-read the DB record
 before writing — don't overwrite. The pattern is `_read_flushed_entries`
 in `processing.py`. The reprocess path in
 `processing.py` pre-stamps in-memory and groups via `_stamp_and_group_entries`
 so convergent identities merge within the same flush. Regular callers of
 `add_entries` do not need to pre-stamp — `add_entries` handles it.
- **Dimension memberships mutation discipline** — merge vs replace on
 subset reprocess, and the no-mutation-after-hand-off rule, are owned
 by `billing-persister-input-guard`.

### 4. Dedup you cannot trust at scale

- `_seen_extras` and `_seen_tags` are in-memory SHA1 sets on `Persister`.
 When they exceed `MAX_PENDING` (5000), they reset to empty with **no log
 and no warning**. If one flush will see more than 5000 unique
 `extras_sha1` or `tags_sha1` values, split the logical batch and call
 `flush()` between halves — otherwise duplicates re-insert.
- `_seen_summary` uses a per-account dict-of-set shape and behaves
 differently from `_seen_extras`/`_seen_tags`. Do **not** assume parity.
- Summary/extras/tags inserts are gated inside `_store` — they only fire
 when the identity has no existing records for the period, or when
 `tags_sha1` actually changed. Bypassing this gate produces duplicate
 summary/extras/tags rows on every flush (ADO 114248).

### 5. Concurrency and scale

- **One `Persister` instance per service-account at a time.** Two concurrent
 Persisters on the same account will split dedup state, race on the shared
 L1/L1_SLIM/L2 collections, and can double-insert summary/extras.
 Serialization is enforced upstream by the job framework; do not break
 it at the application layer.
- Single-identity series is capped by MongoDB: `$slice` truncation at
 `Persister.MONGO_CAP_LIMIT` (65535) and the 16 MB BSON document limit
 (see the `BUGBUG` comments in `persistence.py`). If an identity's series
 can approach either cap, split by time window before persisting.

## Required verification before declaring done

Activate the cost venv (see `cost/README` for setup), then from the repo
root:

```bash
PYTHONPATH=cost:cost/cost:shared python -m pytest \
 cost/tests/cost/billing/dimension_precomputation/unit/test_reprocessing.py \
 cost/tests/cost/billing/dimension_precomputation/integration/test_persistence_integration.py \
 cost/tests/cost/test_persistence.py \
 -v --tb=short
```

If you added a new code path that passes `skip_flush=True`, that path must
have a test that proves a subsequent explicit `flush()` makes the write
visible via `find_records` (round-trip, not just "no exception raised").

## Anti-pattern checklist

Scan the change against each. Any box checked is a defect, not a style nit.

- [ ] Bare `p = persistence.Persister(...)` without a surrounding `with`.
- [ ] `add_flat_entries(..., skip_flush=True)` with no matching `flush()` before
 leaving the logical batch or returning.
- [ ] A read via `find_records` / `stream_records` / `get_identities`
 immediately after a write in the same scope, with no
 `flush_batchers(level=…)` between.
- [ ] Treating the second element of the `add_entries` / `add_flat_entries`
 return as a single `bytes` instead of `list[bytes]`.
- [ ] Two `Persister` instances active against the same `service_account_id`
 at the same time.
- [ ] Pushing >5000 unique `extras_sha1` or `tags_sha1` values through a
 single flush without a split.
- [ ] An identity whose series can exceed `MONGO_CAP_LIMIT` (65535) or 16 MB
 without a time-window split.
- [ ] A new code path that inserts summary/extras unconditionally instead of
 letting the `_store` existing-records gate decide.

## References

Grep by name. Line numbers drift between branches; function names don't.

- `cost/cost/billing/shared/persistence.py`
  - `Persister`, `Persister.__exit__`, `Persister.flush`,
    `Persister.flush_batchers` — context-manager and flush mechanics.
  - `Persister.add_entries`, `Persister.add_flat_entries` —
    return `tuple[ObjectId, list[bytes]]`; auto-flush at `MAX_PENDING`
    unless `skip_flush=True`.
  - `Persister.find_records`, `Persister.stream_records_by_query`,
    `Persister.get_identities` — read paths; require `flush_batchers`
    after writes in the same scope.
  - `Persister._store` — gates summary/extras/tags inserts on the
    existing-records check; do not bypass.
- `cost/cost/billing/shared/processing.py`
  - `_stamp_and_group_entries`, `_read_flushed_entries` — reprocess-path
    pre-stamp grouping and post-flush re-read.

## See also

- **`billing-persister-input-guard`** — what to hand `Persister`: tag-list order,
 `tags_sha1` / `extras_sha1` formation, interval discipline,
 dimension-memberships mutation, identity-hash migrations. Complements
 this skill.

Also real rules, but not about the Persister contract. If your change
touches any of these, investigate independently:

- Per-account job serialization (enforced upstream by the job framework;
  do not break it at the application layer — ADO 122816).
- Kubernetes platform storage (`DefaultPlatformStorage` vs `DefaultStorage`).
- Cost-center aggregation scope (`master_account_ids` vs `tenant_ids`).
- `TagLimiter` skipped-tags hygiene across syncs.
