---
name: billing-persister-input-guard
description: Triggers when preparing, normalizing, or shaping billing records upstream of `Persister.add_entries` / `add_flat_entries` (provider processing, shared processing, dimension_precomputation, identity-hash migrations). Covers the record-content invariants — tags, extras, usage intervals, identity hash, dimension_memberships — that make `Persister` silently drop or duplicate data when they are wrong. Complements `billing-persister-guard`, which covers how to call `Persister`.
---

# Persister Input Guard

`Persister` is faithful: it persists whatever you hand it. When the data you
hand it is wrong in shape or content, it will faithfully drop or duplicate.
Several shipped bugs live in this bucket — the caller built the record the
wrong way, and `Persister` did its job.

If you are reviewing flush / skip_flush / concurrency, you want
`billing-persister-guard`. This skill covers what goes into the record before you
call `add_entries` or `add_flat_entries`.

## When this skill applies

- Provider-specific processing: `cost/cost/billing/aws/processing.py`,
 `cost/cost/billing/azure/`, `azure_csp/`, `azure_ea/`, `azure_mca/`,
 `oci/`, `gcp/`, `saas/`, and
 `platforms/containers/kubernetes/` processing.
- The upstream (pre-Persister) portions of
 `cost/cost/billing/shared/processing.py`.
- `cost/cost/billing/dimension_precomputation/` — stamping and reprocess.
- Migration scripts under `cost/tools/scripts/migrations/` that rewrite
 identity hashes, tags, or extras.

## The invariants

### 1. Identity hash inputs

- **Tag-list order is identity.** `compute_hash_on_key_value_pair`
 (`cost/cost/billing/shared/data_structures.py`) iterates pairs in
 caller-supplied order and does not sort. Same logical tags in different
 order → different `tags_sha1` → duplicates-at-rest that don't dedupe
 against subsequent runs. Build the tag list through a deterministic
 helper: sort by `key` (and by `value` as tiebreaker), canonical string
 form, consistent case. Never construct from a dict/set iteration.
- **Caller dedupes.** Two `KeyValuePair` entries with the same
 `(key, value)` both feed the hasher. Dedupe before handing off.
- **`kind` is invisible to `tags_sha1`.** Only `key` + `value` are
 hashed. If `kind` must distinguish records (K8s `LABEL` vs
 `ANNOTATION`, or platform vs cloud tag sources), encode `kind` into
 the `key` (`label:<name>`, `annotation:<name>`) before constructing
 the pair. Otherwise the two kinds collide and merge.
- **`extras` follows the same rules** — order, dedup, normalization.
- **Pre-stamp identity must be deterministic per logical record.** Same
 semantic input → same `identity_full_sha1` across runs, machines, and
 re-ingestions. Rule 6 below is the hardest form of this.

### 2. Dimension memberships mutation discipline

- On a subset reprocess, use `merge_dimension_memberships` in
 `cost/cost/billing/dimension_precomputation/stamper.py`. Do not use
 `compute_and_write_memberships` in the same file — it replaces the
 full `dimension_memberships` list and wipes every dimension you did
 not include in the subset, silently discarding cross-dimension
 attributions on every partial run (ADO 122609).
- **Do not mutate** `dimension_memberships`, `tags`, or `extras` on a
 record after you have handed it to `Persister`, or between writes
 and reads in the same flush cycle. Post-hand-off mutations poison
 dedup and reconciliation.

### 3. Time intervals

- `usage_start < usage_end`. Intervals within the same
 `(identity, tags_sha1)` group must be pair-wise non-overlapping.
 `_reconcile` / `_merge_updates` in `persistence.py` merge adjacent
 intervals by `usage_start`/`usage_end` and `tags_sha1`; overlaps
 silently collapse distinct records into one (ADO 121092 split
 `_merge_updates` to honor `tags_sha1`; the caller still owns
 non-overlap within each group).
- **Provider-side date normalization happens at the boundary.** Provider
 transforms that adjust `usage_start` / `usage_end` (e.g. AWS EDP
 discount classification routing `EDP_DISCOUNT` through
 `timestamp_aligned_with_granularity` — ADO 120973) must have a unit
 test asserting, for a synthetic input, that emitted intervals satisfy
 `start < end` and are pair-wise non-overlapping within each
 `(identity, tags_sha1)` group. Without the test, an off-by-day in the
 transform produces silent overlap collapse during reconciliation.
- **Cutoff alignment.** Records at `cutoff_timestamp_start` /
 `cutoff_timestamp_end` get trimmed by `_merge_updates` inside
 `Persister`. Records that straddle the cutoff risk dropped halves —
 split the record at the cutoff in the caller before hand-off.

### 4. Upstream filtering (identity scope)

- **Filter stale identities by `series_start` / `series_end`.** Skip
 identities whose latest activity is outside the current processing
 interval. Without this filter, every reprocess cycle drags in dormant
 identities and re-enqueues redundant summary/extras work; at scale
 this saturates the batchers (caller-side filter introduced in
 ADO 114248). Distinct from `billing-persister-guard`'s Persister-side
 "existing records" gate inside `_store`.

### 5. Cross-batch pre-stamp grouping

- When the caller batches multiple pre-stamp identities for one account
 across a sequence of `add_flat_entries(..., skip_flush=True)` calls,
 pre-compute the post-stamp hash in memory and **group entries by the
 post-stamp hash before flushing**. Convergent post-stamp hashes that
 surface across flush boundaries without a re-read overwrite earlier
 records with the convergent partial — observed at scale as significant
 silent data loss in reprocess runs (ADO 122312). See
 `_stamp_and_group_entries` and `_read_flushed_entries` in
 `cost/cost/billing/shared/processing.py` for the canonical pattern.
- `billing-persister-guard` covers the re-read mechanics. This skill covers
 the caller's obligation to pre-stamp at all.

### 6. Identity-hash formula changes require a migration (strict)

Any change to what feeds `identity_full_sha1` — tag normalization,
dimension set, rounding, field inclusion, string canonicalization —
ships with a migration script in the same change.

- **No exception** for "this change cannot shift existing hashes." If
 you believe it cannot, the migration is a no-op that runs, logs
 "0 records updated," and exits — and that is fine. The marginal cost
 of a no-op migration is trivial; the cost of undetected hash drift
 is months of silent duplicates-at-rest that only surface via
 consolidation reports or customer-visible totals.
- Reference shape: `regenerate_identities` in
 `cost/tools/scripts/migrations/fix_billing_line_item_identities.py`
 (recompute, compare, rewrite); progress-tracking skeleton in
 `cost/tools/scripts/migrations/update_l1_identity_sha1.py`.
- This rule applies equally to `tags_sha1` / `extras_sha1` formula
 changes — they feed the identity chain and dedup guards.

## Required verification before declaring done

Every change that touches record shape must have tests asserting:

1. **Tag-order stability.** The same logical tag set built in two
 different orders produces the same `tags_sha1`.
2. **Interval non-overlap.** For a synthetic per-provider input,
 emitted intervals satisfy `start < end` and are pair-wise
 non-overlapping within each `(identity, tags_sha1)` group.
3. **Cutoff splitting.** A record straddling the cutoff is split at
 the cutoff before `add_entries` is called.
4. **Identity stability.** For a fixture record, `identity_full_sha1`
 is byte-identical across runs. If the formula changed, a migration
 covering existing rows ships in the same change.

Activate the cost venv (see `cost/README` for setup), then from the repo
root:

```bash
PYTHONPATH=cost:cost/cost:shared python -m pytest \
 cost/tests/cost/billing/dimension_precomputation/unit/test_reprocessing.py \
 cost/tests/cost/billing/dimension_precomputation/integration/test_persistence_integration.py \
 cost/tests/cost/test_persistence.py \
 -v --tb=short
```

## Anti-pattern checklist

Scan the change against each. Any box checked is a defect. These are
caller-side record-shape pitfalls; `billing-persister-guard`'s checklist
covers the mechanics of calling Persister and is complementary.

- [ ] Tag list built from a dict or set iteration (order non-deterministic).
- [ ] Tag list contains duplicate `(key, value)` pairs.
- [ ] Relying on `tags_sha1` to distinguish records that differ only by
 tag `kind`.
- [ ] Mutating `tags`, `extras`, or `dimension_memberships` on a record
 after hand-off to `Persister` or between writes and reads in the
 same flush cycle.
- [ ] Using `compute_and_write_memberships` on a subset reprocess (use
 `merge_dimension_memberships`).
- [ ] `usage_start >= usage_end`, or overlapping intervals within a
 single `(identity, tags_sha1)` group.
- [ ] A record that straddles `cutoff_timestamp_start` or
 `cutoff_timestamp_end` without being split at the cutoff.
- [ ] Re-processing every identity each cycle without a
 `series_start` / `series_end` filter (stale-identity flood).
- [ ] Calling `add_flat_entries(..., skip_flush=True)` multiple times
 across the same account without pre-computing post-stamp hashes
 and grouping by them before flushing.
- [ ] Changing any input to `identity_full_sha1` / `tags_sha1` /
 `extras_sha1` without shipping a migration script in the same
 change (even a no-op one).

## References

Grep by name. Line numbers drift; function names don't.

- `cost/cost/billing/shared/data_structures.py`
  - `compute_hash_on_key_value_pair`, `compute_hash_on_string_strict`,
    `generate_identities`, `timestamp_aligned_with_granularity`.
- `cost/cost/billing/shared/persistence.py`
  - `Persister.add_entries`, `Persister.add_flat_entries` — call sites
    governed by this skill's record-shape rules.
  - `Persister._reconcile`, `Persister._merge_updates` — interval merge
    that silently collapses overlapping records within
    `(identity, tags_sha1)`.
- `cost/cost/billing/dimension_precomputation/stamper.py`
  - `merge_dimension_memberships` (subset reprocess; correct).
  - `compute_and_write_memberships` (full replace; wipes unrelated
    dimensions on subset use — do not call from subset paths).
- `cost/cost/billing/shared/processing.py`
  - `_stamp_and_group_entries`, `_read_flushed_entries` — reprocess
    pre-stamp grouping and post-flush re-read.
- Migration script shape (run when an identity-hash input changes):
  `cost/tools/scripts/migrations/fix_billing_line_item_identities.py`
  (`regenerate_identities`) and
  `cost/tools/scripts/migrations/update_l1_identity_sha1.py`
  (progress-tracking skeleton; identity-migration scaffolding from
  ADO 118430).

## See also

- `billing-persister-guard` — how to call `Persister` correctly (context
 manager, flush, skip_flush, read-after-write, concurrency, 16 MB /
 `MONGO_CAP_LIMIT`).
- Per-provider billing edge cases (AWS CUR column shifts, Azure price
 sheet parsing, OCI pagination, GCP export schema) — handled in the
 relevant provider module; not rules for this skill.
