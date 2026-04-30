---
name: billing-plan-scope-probe
description: Triggers when you need to answer "does this billing-plan rule's scope actually match any source line items?" without standing up a plan-apply run. Submits the rule's `scope` object verbatim as `filters` on `POST /v2/billing/aggregation/trend` against the source SA and widens the query to see what is (and isn't) matched. Use inside `/billing-plan-diagnose` Step 2, or any time you suspect a plan is authored against a scope that never matches real storage (wrong tenant, wrong currency, wrong provider). Complements `billing-plan-diagnose` (full playbook) and `billing-plan-dev2-repro` (live repro once the scope bug is isolated).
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
(`rules.py:830`) and would need a separate trend call.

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

**Selector, not converter.** Dispatches at
`cost/cost/billing/provider/__init__.py:615-620`
(`_handle_currencies` → `$in` on
`PersistedBillingRecord.FIELDS_currency`). It filters on the stored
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

Dispatch at `cost/cost/billing/provider/__init__.py:305-316`
(`_handle_service_account_statuses`) builds an allowlist of
service_account_ids and `$in`s them. **Cost-center SAs are created
`NOT_ONBOARDED`** (`cost/cost/billing_plans/rules.py:2273`, `:2303`), so
any widget or probe carrying `statuses: ["Active"]` silently drops
every CC. Relevant for diagnosing widget-side zero, not scope-match on
source SAs. Cross-reference ADO 126780.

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
 Step 2 of that.
- **`/billing-plan-dev2-repro`** — once scope is confirmed good on
 preview but no rows materialize, stand up a live repro on dev2 to
 run the writer under branch code.

## Working principles

### Preview is read-only diagnostic; dev2 is the live repro platform

Preview cannot be deployed on demand — we do not control what build is running there. Its role when verifying a fix is:

- **Preview**: observe the current state of the repro, inspect data shape, identify characteristics/artifacts that help diagnose (e.g. wrong currency on a sub-account, identity hash shape, widget network call). Read-only.
- **dev2**: platform for live repros. If we need to run the branch's code against realistic data, that's where we set up preconditions and trigger processing.

**Why:** Preview deploys are governed by the release pipeline, not the engineer. Treating preview as "run my fix here" creates a false mental model and wastes cycles waiting for deploys or triggering processing that runs pre-fix code.

**How to apply:** When planning verification for a bug with QA repro on preview, structure the plan as: (a) preview = diagnostic snapshot, (b) local unit test = mechanism check, (c) dev2 = live e2e if a live repro is still needed. Don't propose deploying to preview; don't propose changing state on preview beyond reads.

### Don't conflate "working as written" with "working as designed"

When a fix is deployed and its literal output matches the code (e.g., code says "stamp X with Y" and Y appears), that is **"working as written"** — tautologically true as long as the code runs at all. It is **not** evidence that the fix's design addresses the bug the user is actually reporting. "Working as designed" requires separately demonstrating that the change's literal effect corresponds to the mechanism that drives the observable symptom.

**Why:** If I call literal-effect observation "the fix's mechanism is working" I make the next step look smaller than it is and set up a premature "done" claim. The user has to correct me, and we lose time re-scoping.

**How to apply:** When a fix is deployed, separate two claims in any status write-up:

- (A) *Did the deployed code produce the effect its diff claims?* — answerable by observation; tautological unless the code didn't run at all.
- (B) *Does that effect close the user-observable bug?* — requires evidence from the downstream data path / user workflow, independent of (A).

Never write "mechanism is working" based solely on (A). Write "literal effect observed" or "code is running as written" instead, and explicitly defer (B) as an open question until data-path evidence lands. Applies to CoreStack bug-fix verification in general.

### Don't declare API gaps as absolutes from a partial swagger scan

Do not write a plan that frames endpoints as "gaps" / "doesn't exist publicly" based on a narrow swagger grep. Claims like "no `/v1/account_masters/*` endpoint" cause the user to push back because the right path was `/v1/master_accounts/*` all along (and `applied_version` state lives inside `billing_plans/version/{id}.statuses`, not at a separate URL).

**Why:** Bad gap-claims poison the plan — they lead to unnecessary dev2 stand-up, unneeded DB queries, or phantom blockers. The user reads them and has to correct the same mistake every time.

**How to apply:** Before the plan declares *any* API gap:
1. Search swagger for at least three naming variants (`snake_case`, `camelCase`, reversed word order like `account_master` ↔ `master_account`).
2. Scan by tag, not only by path substring (swagger paths tagged `BillingPlanDefinitions` / `BillingPlanDefinitionVersions` expose the full lifecycle even when path strings don't contain obvious keywords).
3. Check whether the data is embedded in a sibling object (e.g., per-SA apply status lives on the plan version, not a separate `applied_versions` path).
4. Only declare a gap when all of the above turn up nothing. If unsure, write "haven't located yet" not "doesn't exist."

The CoreStack external API catalogues 738 paths in `cs-external-api/codegenerator/spec/swagger.json`; treat that as the authoritative source before making negative claims.

