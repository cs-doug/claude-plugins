---
name: billing-plan-scope-probe
description: Triggers when you need to answer "does this billing-plan rule's scope actually match any source line items?" without standing up a plan-apply run. Submits the rule's `scope` object verbatim as `filters` on `POST /v2/billing/aggregation/trend` against the source SA and widens the query to see what is (and isn't) matched. Use inside `/billing-plan-diagnose` Step 2, or any time you suspect a plan is authored against a scope that never matches real storage (wrong tenant, wrong currency, wrong provider). Do NOT use to probe the destination CC SA — that's `/billing-plan-diagnose` Step 6. Complements `billing-plan-diagnose` (full playbook).
---

# Billing Plan Scope Probe

A plan with a mis-authored `scope` writes zero allocation rows even when
plan-apply runs to terminal success. This skill isolates scope-match
failure *without* running plan-apply: take the rule's `scope` object
(a composite `QueryOperatorBinaryLogic`) and submit it verbatim as the
`filters` block on `POST /v2/billing/aggregation/trend`.

If the scope-as-filter returns non-zero series, the scope matches source
line items — allocation should produce rows, so the bug is downstream
(apply didn't run, promotion didn't run, or stamping wrong currency). If
it returns zero, the scope misses source data and no downstream fix can
help. Fix the scope.

## When to invoke

- Inside `/billing-plan-diagnose` at Step 2.
- Anywhere you see "plan applied successfully but no DCC rows" and want
 to rule scope-match out before chasing the writer.
- After a plan version edit: re-probe immediately to confirm the new
 scope selects source rows before re-triggering finance_daemon.

Do NOT use this to probe the *destination* (CC SA) — this probes the
source metric against the source SA. CC rows are keyed on the target
(`_allocate_by_adjustment_factors` in `cost/cost/billing_plans/rules.py`
sets `new_line_item.service_account_id = target`); destination probing
needs a separate trend call against the CC SA — see
`/billing-plan-diagnose` Step 6.

## Environment

- Preview: `https://preview-api.corestack.io`; creds
 `<devkit>/cost/tests/api/.env.preview`. Direct HTTPS; the
 `localhost:4000` tunnel is often broken — fall back to direct.
- Dev2: `<devkit>/cost/tests/api/.env.dev2`. Tunnel
 `localhost:4000` usually works.
- Auth: `POST /v1/auth/tokens` with `{"username", "password"}` →
 `token.access_token` goes in `X-Auth-Token`.

## Procedure

### 1. Pull the rule's scope

```
GET {BASE}/v1/billing_plans/{plan_sys_id}
GET {BASE}/v1/billing_plans/version/{head_version_sys_id}
```

From the version response, extract `details.rules[i].scope`. Capture
also `details.rules[i].source_metric` (probe uses this as
`billing_source`), and the rule's `start_date` / `end_date`.

The scope is a composite — typically
`{"__type": "QueryOperatorBinaryLogic", "a": {...}, "b": {...}, "op": "And"}`
with `TenantQueryOperator` / `ServiceAccountQueryOperator` /
`ServiceAccountNativeDetailsQueryOperator` / `CurrencyQueryOperator` as
leaves. The binary's child fields are named **`a`** and **`b`** (not `left`/`right`);
submit the object verbatim as returned by the API.

### 2. Submit the scope as trend `filters`

```json
POST {BASE}/v2/billing/aggregation/trend
Headers:
 X-Auth-Token: <token>
 Content-Type: application/json
Body:
{
 "start_date": "2026-03-01T00:00:00Z",
 "end_date": "2026-05-01T00:00:00Z",
 "granularity": 86400,
 "billing_source": "<rule.source_metric>",
 "service_account_ids": ["<candidate_source_sa_id>"],
 "filters": <rule.scope verbatim>
}
```

Request model: `shared/corestack_external_sdk/models/billing_aggregation_trend_request.py`
(`class BillingAggregationTrendRequest(BillingAggregationRequest)`).
Response model: `billing_aggregation_trend_result.py`.

### 3. Read the outcome

| series length | series totals | Interpretation |
|---|---|---|
| 0 | — | Scope matches zero rows for this source SA in the window. Widen per Step 4 to localize. |
| >0 | 0.0 everywhere | Scope matches identity but all rows are empty-valued. Check the date window and source SA ingestion. |
| >0 | >0 somewhere | Scope matches source data. Bug is downstream (apply, promotion, or stamping). Return to `/billing-plan-diagnose` Step 4. |

`identity.currency` in the response is **decorative** — it is not a
reliable signal of storage currency (on dev2 records stored with
`currency="INR"` come back with `identity.currency="USD"` in the response
envelope). To probe storage currency, add a `CurrencyQueryOperator(["X"])`
to `filters` and observe which currency matches; do not read it off
`identity.currency`.

### 4. Widening (only on zero-series results)

Fire the same query with progressively weaker filters. Each tier that
stays zero isolates the offending leaf.

```json
// Tier 1: drop CurrencyQueryOperator leaves (if present)
"filters": <scope with CurrencyQueryOperator removed>

// Tier 2: drop ServiceAccountNativeDetailsQueryOperator
"filters": <scope with native-details removed>

// Tier 3: keep only TenantQueryOperator
"filters": {"__type": "TenantQueryOperator", "tenant_ids": [...]}

// Tier 4: no filters at all (sanity check — source SA has data)
"filters": null
```

If Tier 4 returns zero, the source SA has no ingested line items in the
window — the scope-match question is moot, ingest first. If Tier 4 is
non-zero and a narrower tier kills it, the offending leaf is the one
added between those two tiers.

## Operator gotchas

### `QueryOperatorBinaryLogic.op`

Lives at `shared/corestack_external_sdk/models/query_operator_binary_logic.py`.
`op` values are `"And"`, `"Or"`, `"Xor"` — capitalized, not `AND` /
`OR`. Wrong casing silently rejects the whole filter and you get back
every row (false "scope matches" reading). Always check response
`identity` fields line up with the intended subset.

Minimal binary:

```json
{
 "__type": "QueryOperatorBinaryLogic",
 "a": {"__type": "TenantQueryOperator", "tenant_ids": ["67c5405f424280e760ec055a"]},
 "b": {"__type": "ServiceAccountQueryOperator", "service_account_ids": ["68ef403a6f0a9eb7adfba462"]},
 "op": "And"
}
```

To combine three leaves, nest: `{a: A, b: {a: B, b: C, op: And}, op: And}`.

### `CurrencyQueryOperator`

Lives at `shared/corestack_external_sdk/models/currency_query_operator.py`.
Field is plural `currencies`.

```json
{"__type": "CurrencyQueryOperator", "currencies": ["AUD"]}
```

**Selector, not converter.** Dispatches via `_handle_currencies` in
`cost/cost/billing/provider/__init__.py` — `$in` on
`PersistedBillingRecord.FIELDS_currency`. It filters on the stored
`currency` field of the record, *not* the SA's label. A row under an
AUD-labeled SA stamped with storage `currency="USD"` is matched by
`["USD"]`, never by `["AUD"]`. This is the mechanism that drops
correctly-allocated rows when the writer stamps the wrong currency.

### `ServiceAccountStatusQueryOperator`

Lives at `shared/corestack_external_sdk/models/service_account_status_query_operator.py`.
Field is plural `statuses`.

```json
{"__type": "ServiceAccountStatusQueryOperator", "statuses": ["active"]}
```

The enum values are lowercase strings — observed `"active"` and
`"not_onboarded"` in Mongo dumps and HAR requests. Wrong casing is silently
accepted but matches nothing.

Dispatch via `_handle_service_account_statuses` in
`cost/cost/billing/provider/__init__.py` — builds an allowlist of
`service_account_id`s and `$in`s them. **Cost-center SAs are created
`NOT_ONBOARDED`** (inside `_create_cost_center_dimension_account` in
`cost/cost/billing_plans/rules.py`), so any widget or probe carrying
`statuses: ["Active"]` silently drops every CC. Relevant for diagnosing
widget-side zero, not scope-match on source SAs. Cross-reference
ADO 126780.

## Interpretation cheat sheet

- Scope probe zero + unfiltered query zero on same source/window → ingest
 problem. Scope question is moot.
- Scope probe zero + unfiltered query non-zero → scope is wrong. Walk
 tiers to find the offending leaf. Common culprits: stale `tenant_ids`
 after a migration, `currencies=["USD"]` hard-coded into a rule that
 should see INR/AUD.
- Scope probe non-zero, same SA trend with `billing_source=dimension_true_cost`
 and `service_account_ids=[CC]` is zero → scope is fine, allocation
 didn't write. Return to `/billing-plan-diagnose` Step 4 (applied_versions
 + background_jobs) and Step 5 (L1/L2 counts).
- Scope probe non-zero and DCC trend against CC is non-zero → rows
 exist. Probe widget-side: `/billing-plan-diagnose` Step 6-7.

## Companion skills

- **`/billing-plan-diagnose`** — full 8-step playbook. This skill is
 Step 2. When scope-match is confirmed but no rows materialize, the
 diagnose playbook covers the live-repro path on dev2 (Step 4–7
 verification, finance_daemon trigger, CC SA + L1/L2 checks).
