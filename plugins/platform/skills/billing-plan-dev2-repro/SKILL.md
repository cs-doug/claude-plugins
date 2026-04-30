---
name: billing-plan-dev2-repro
description: Triggers when preview-only diagnosis is exhausted and you need to verify billing-plan behavior end-to-end against the branch's code on live data. Walks through creating or promoting a new plan version on dev2, triggering `finance_daemon` with a MM-YYYY backfill window, and inspecting `heatstack.service_account_details`, `billing_plans_applied_versions`, `background_jobs`, and `billing_{prefix}_line_items_l1`/`_l2` via the dev2 Mongo MCP. Use when `/billing-plan-diagnose` Step 4-7 requires branch-code evidence that preview API-only signals cannot give you.
---

# Billing Plan Dev2 Repro

## MCP setup

This skill talks to MongoDB through Claude MCP servers configured per
environment. Configure one Mongo MCP server per environment you need to
read (commonly: `dev2`, `preview`, `us3`, `msprod`); the skill body
references them as "the dev2 Mongo MCP", "the preview Mongo MCP", etc.
Bind your local MCP names to those labels (e.g. via `claude mcp add`)
before invoking. Billing collections live in database
`billing_and_cost_analytics`.

Preview is read-only — you cannot deploy branch code there. To verify
that a branch's writer produces rows with the right currency / keys /
shape, you need a live run on dev2 with real billing data. This skill
is the turn-key recipe for that: pick a non-USD source SA that has
ingested line items, post a plan version that forces the discriminator
(e.g. `target.currency="USD"` vs `line_item.currency="INR"`), trigger
`finance_daemon`, and walk the Mongo evidence chain.

## When to invoke

- `/billing-plan-diagnose` Step 4 returned inconclusive on preview
 (API-only signals exhausted).
- You have a branch fix that changes allocation writer behavior and you
 need a test that isn't absorbed by unit-test mocks. The
 non-discriminator pattern (see `/billing-plan-diagnose` → "Unit-test-
 non-discriminator pattern") makes dev2 repro the authoritative check.
- You need to confirm a new plan shape emits the expected rows before
 promoting to preview / production.

## Environment

- **Dev2 API**: tunneled on `localhost:4000`; creds
 `<devkit>/cost/tests/api/.env.dev2`. Direct HTTPS
 generally not used for dev2.
- **Dev2 Mongo**: the dev2 Mongo MCP server. Billing collections live
 in database `billing_and_cost_analytics`. Use `list-collections` to
 discover the cluster-specific `billing_<prefix>_line_items_l1` /
 `_l1_slim` / `_l2` names.
- **Config (for in-process scripts, rarely needed here)**:
 `<corestack-conf>/cost-dev2-2403.conf`.
- **Devkit harness**: `<devkit>/cost/tests/api/` — env files,
 conftest, precedent scripts.
- **Branch deploy**: Confirm the dev2 deploy has the branch you care
 about before triggering. A repro against `main` proves nothing about
 your fix.

## Pick a non-USD source SA with live line items

Use the dev2 Mongo MCP. Known candidates (refresh by querying
`service_accounts` + counting `billing_*_line_items_l2`):

- **INR**: `FinOps_OCI_INR` (`688a8e42da6c0f66fd8a08be`). Multiple
 sibling INR SAs exist — flexibility if you want a clean tenant.
- **INR / OCI (prior repro)**: `OCI_account` (`6862b5901e64c33e240f2649`),
 tenant `6862a20d02de9dcc08a1f0ed`, ~271 rows in
 `billing_line_items_l2` as of 2026-04-22.
- **CAD**: `CL_SaaS_QA_AUTOMATION` (`699d652ad0a3b56e3da5ef50`). Only
 one CAD SA — less room for error.

Confirm the SA still has rows in the target window before proceeding:

```js
// Pseudocode for dev2 Mongo MCP call:
count({
 database: "billing_and_cost_analytics",
 collection: "billing_<prefix>_line_items_l2",
 query: {
 service_account_id: ObjectId("6862b5901e64c33e240f2649"),
 usage_start: {"$gte": ISODate("2026-02-01T00:00:00Z"),
 "$lt": ISODate("2026-04-01T00:00:00Z")}
 }
})
```

If zero, either widen the window or pick a different source SA. Do not
trigger `finance_daemon` hoping to backfill the ingest — that job
allocates, it does not ingest raw billing.

## Compose the plan version

The highest-signal test is a **currency mismatch** between the source
line item and the target's declared currency. Pre-fix code used
`target.currency` to stamp CC SAs; post-fix code uses
`line_item.currency`. Forcing a mismatch makes the two paths produce
different observable outputs (new CC created vs existing CC reused).

### Option A — Promote a new version of an existing plan

Cheapest when a plan shape already exists on dev2. The cleanest approach
is to **read the existing head version and copy its `details` structure**,
then mutate only the leaves you want to change. This avoids reinventing
the nested rule shape from scratch.

Fetch the existing plan + head version first:

```
GET {BASE}/v1/billing_plans/{existing_plan_sys_id}
GET {BASE}/v1/billing_plans/version/{existing_head_version_sys_id}
```

Grab `details` verbatim from the response, mutate the scope / target
leaves in memory, then POST:

```
POST {BASE}/v1/billing_plans/version/create
Body:
{
 "definition": {"sysId": "<existing_plan_sys_id>", "table": "BillingPlanDefinition"},
 "predecessor": {"sysId": "<existing_head_version_sys_id>"},
 "details": <copied-and-mutated details block>
}
```

**Required shape notes** (learned the hard way):
- `definition` is nested with `sysId` and `table`; there is no top-level
 `plan_sys_id` field. Omitting `table` gets a 400.
- `predecessor.sysId` is required. Without it the API returns 400
 `"Predecessor version invalid/not found"`.
- The `details.rules[]` structure is **nested**: top-level entry is
 `BillingRuleRoot` which carries scope + date range + `source_metric` /
 `destination_metric` + an inner `rules: []` array; the inner entries
 are `BillingRuleAllocationEqual` (or `BillingRuleAllocationPercentage`)
 which carry the actual `targets: []`. Do not put `targets` on
 `BillingRuleRoot` directly.
- `QueryOperatorBinaryLogic` child fields are `a` and `b`, not
 `left`/`right`. `op` values are capitalized (`"And"`, `"Or"`, `"Xor"`). - `AllocationDimensionGroupingTarget` requires all of `tenant_id`,
 `currency`, `dimension_id`, `dimension_name`, `grouping_rule_id`,
 `grouping_rule_name`. Partial shapes silently drop.

Minimal working shape for the discriminator test (INR source, USD
target currency to force the mismatch):

```json
{
 "details": {
 "rules": [{
 "__type": "BillingRuleRoot",
 "name": "114158 INR DCC test",
 "is_active": true,
 "source_metric": "raw_cost",
 "destination_metric": "dimension_true_cost",
 "start_date": "2026-02-01T00:00:00Z",
 "end_date": "2027-01-01T00:00:00Z",
 "scope": {
 "__type": "QueryOperatorBinaryLogic",
 "a": {"__type": "TenantQueryOperator", "tenant_ids": ["<source_sa.tenant_id>"]},
 "b": {"__type": "ServiceAccountQueryOperator", "service_account_ids": ["<source_sa_id>"]},
 "op": "And"
 },
 "rules": [{
 "__type": "BillingRuleAllocationEqual",
 "name": "114158 inner",
 "is_active": true,
 "start_date": "2026-02-01T00:00:00Z",
 "end_date": "2027-01-01T00:00:00Z",
 "scope": {
 "__type": "QueryOperatorBinaryLogic",
 "a": {"__type": "BillingLineItemTypeQueryOperator", "line_item_types": ["Usage"]},
 "b": {"__type": "CurrencyQueryOperator", "currencies": ["INR"]},
 "op": "And"
 },
 "targets": [{
 "__type": "AllocationDimensionGroupingTarget",
 "tenant_id": "<dimension_tenant_id>",
 "currency": "USD",
 "dimension_id": "<dimension_sys_id>",
 "dimension_name": "<dimension_name>",
 "grouping_rule_id": "<grouping_rule_sys_id>",
 "grouping_rule_name": "<grouping_rule_name>"
 }]
 }]
 }]
 }
}
```

Then promote the new version to head + release (these are PATCH, not
POST):

```
PATCH {BASE}/v1/billing_plans/version/{new_version_sys_id}/make_head
PATCH {BASE}/v1/billing_plans/version/{new_version_sys_id}/make_release
```

The plan definition's `is_active` flag is independent. Most existing
plans already have `is_active=true`; confirm with the `GET` from the
first step. If it's false, activate — but the set-state endpoint's body
shape varies; read `cs-external-api/resources/billing_plans.py` (search
for `set_state`) for the exact expected form before POSTing.

### Option B — Create a new plan

Use `POST /v1/billing_plans/create` then the version-create call above.
Only do this when you need tenant/master_account isolation; otherwise
Option A is faster and leaves fewer artifacts.

### Scope-match check (do not skip)

Before triggering `finance_daemon`, run `/billing-plan-scope-probe`
against the new version. If the scope-as-filters returns zero for the
chosen source SA and window, the run will produce nothing regardless
of allocator correctness. Fix the scope first.

## Trigger finance_daemon

```
POST {BASE}/v1/cost/finance_daemon/{source_sa_id}
Body:
{
 "backfill_month_start": "02-2026",
 "backfill_month_end": "03-2026"
}
```

The window format is `MM-YYYY`, not `YYYY-MM`. Confirm via the 200
response and note the dispatched `BackgroundJobPayloadForCloudUsageBilling`
job id.

## Watch the job

`background_jobs.status="Pending"` means **actively running**, not
queued-waiting.
Poll the dev2 Mongo MCP:

```js
find({
 database: "billing_and_cost_analytics",
 collection: "background_jobs",
 query: {"_id": ObjectId("<returned_job_id>")},
 projection: {status: 1, execution_start: 1, last_log_entry: 1,
 ended_at: 1, finished_at: 1, error: 1}
})
```

- `status="Pending"` with `execution_start` set and `last_log_entry`
 advancing → running, keep polling.
- `status="Succeeded"` or `ended_at` / `finished_at` set → terminal
 success; proceed to verification.
- `status="Failed"` with `error` populated → read the error payload and
 the log entries; the repro stalls here until fixed.

## Verification chain (Mongo, in order)

### 1. Cost-center SAs created with correct currency

CC service accounts live in `heatstack.service_account_details`, not in
a `service_accounts` collection. (`billing_and_cost_analytics.service_accounts`
exists but is empty on dev2.)

```js
find({
 database: "heatstack",
 collection: "service_account_details",
 query: {
 name: {"$regex": "^CostCenter_<dimension>(_.*)?$"},
 // narrow by created_at if there are older CCs on the same name
 created_at: {"$gte": <job_start_time>}
 },
 projection: {name: 1, currency: 1, status: 1, created_at: 1,
 native_details: 1, tenant_id: 1, parent_id: 1}
})
```

Expected under the post-fix branch: new CC SAs stamped with
`currency=<source_line_item_currency>` (e.g. `INR`), `status="NotOnboarded"`.

If the pre-existing USD CC is still present unchanged and a new INR CC
appeared, dedup miss on currency confirms post-fix behavior (the fix
passes `line_item.currency` into `find_duplicates`, so a USD CC does
not satisfy an INR-currency match).

If a new CC SA was created with `currency="USD"` even though the source
line items are INR, the fix did not reach the SA-creation path. File a
backend bug against `cost/cost/billing_plans/rules.py:2239-2319`
(`_create_cost_center_dimension_account`) and its callers at `:947`,
`:972`, `:1002`, `:1075`, `:1169`, `:1268`, `:1351`, `:1450`.

### 2. Allocated rows in L1 (authoritative for the writer)

L2 promotion may lag the writer; L1 is what the allocator wrote:

```js
find({
 database: "billing_and_cost_analytics",
 collection: "billing_<prefix>_line_items_l1",
 query: {
 service_account_id: ObjectId("<new_cc_sa_id>")
 },
 projection: {service_account_id: 1, delegate_service_account_id: 1,
 currency: 1, series: 1, usage_start: 1, usage_end: 1},
 limit: 5
})
```

Expected: rows keyed on the new CC SA, `delegate_service_account_id`
pointing at the source SA, `currency` matching the source line item's
currency. Schema-peek the collection before depending on field names —
the rule-trace / plan-trace field name drifts between clusters.

### 3. L2 rows (once promotion runs)

```js
count({
 database: "billing_and_cost_analytics",
 collection: "billing_<prefix>_line_items_l2",
 query: {service_account_id: ObjectId("<new_cc_sa_id>")}
})
```

Trend endpoint reads `billing_{prefix}line_items_l2` by default
(`cost/cost/billing/shared/persistence.py:1198`). Until promotion runs,
`/v2/billing/aggregation/trend` against the new CC will return empty
even though the writer succeeded.

### 4. API reflection

Once L2 is populated:

```json
POST {BASE}/v2/billing/aggregation/trend
Body:
{
 "start_date": "2026-02-01T00:00:00Z",
 "end_date": "2026-04-01T00:00:00Z",
 "granularity": 86400,
 "billing_source": "dimension_true_cost",
 "service_account_ids": ["<new_cc_sa_id>"],
 "filters": {"__type": "CurrencyQueryOperator", "currencies": ["INR"]}
}
```

Expected: non-zero totals. Repeat without `filters` — both should be
non-zero if the writer stamped correctly.

## Outcome matrix

| Observation | Diagnosis |
|---|---|
| New CC SA created with source currency; L1 rows stamped source currency | Post-fix writer correct. Close the fix branch with dev2 evidence. |
| Existing USD CC reused; all allocation landed on USD CC | Pre-fix behavior — fix not deployed or not reached on this path. |
| New CC SA with correct currency, but L1 rows stamped a different currency | Fix reached SA metadata; sibling writer still stamps wrong. Investigate `_allocate_by_adjustment_factors` (`rules.py:~764`) and writers 1660-1840. |
| No new CC SA, no new L1 rows, scope probe passed | Plan-apply didn't reach the writer. Inspect `background_jobs` error and `billing_plans_applied_versions` for the source SA. |
| New L1 rows with correct currency; L2 empty indefinitely | Promotion pipeline bug — independent of the currency fix; file separately. |

## Key code pointers

Grep by name — line numbers drift.

- `cost/cost/billing_plans/rules.py`
 - `:830` — `new_line_item.service_account_id = target`.
 - `:832` — `delegate_service_account_id` set to the source.
 - `:2239-2319` — `_create_cost_center_dimension_account`.
 - `:2273`, `:2303` — CC SAs created `status=NOT_ONBOARDED`.
- `cost/cost/billing_plans/actions.py:225-241` — `statuses[]` is per-SA
 billing-sync, not plan-apply.
- `cost/cost/billing/shared/persistence.py:1198` — trend reads
 `billing_{prefix}line_items_l2`.
- `cost/cost/billing/provider/__init__.py:305-316` —
 `ServiceAccountStatusQueryOperator` allowlist.
- `cost/cost/billing/provider/__init__.py:615-620` —
 `CurrencyQueryOperator` is selector `$in` on stored currency.

## In-process scripts (rare)

If you need to run cost tooling against dev2 from outside `bin/cost`, (cwd, PYTHONPATH, venv)
and Prefer the API-triggered path above;
reach for in-process scripts only when the API doesn't expose what you
need.

## Companion skills

- **`/billing-plan-diagnose`** — full 8-step playbook. This skill is
 the Step 4-7 verification path under branch code.
- **`/billing-plan-scope-probe`** — run before triggering
 `finance_daemon` to confirm the new scope matches source data. A
 scope-miss on a fresh version wastes an entire daemon cycle.

## Working principles

### Read the actual SDK model class before constructing a request body

Before composing any CoreStack API request body, open the actual SDK model class in `shared/corestack_external_sdk/models/` and use its field names verbatim. Do not infer field names from analogies ("binary op probably has left/right") or from partial response samples.

Real gotchas caught only by reading the model:
- `QueryOperatorBinaryLogic` uses children `a` and `b`, not `left` / `right`. Wrong names are silently accepted in some cases and break the filter meaning in others.
- `QueryOperatorBinaryLogic.op` values are `"And"` / `"Or"` / `"Xor"` — capitalized, not `"AND"`.
- `ResourceQueryTagKey` uses plural `tag_keys`, not `tag_key`.
- `CurrencyQueryOperator` uses plural `currencies`, not `currency`.
- `ServiceAccountStatusQueryOperator.statuses` values are lowercase strings (`"active"`, `"not_onboarded"`), not uppercase enum names.
- `BillingAggregationTrendRequest` vs `BillingAggregationTrendResult` are separate classes — don't extrapolate response shape from request shape.

**Why:** The cs-external-api gateway often validates and accepts JSON with wrong field names — missing fields just get defaults, extra fields get dropped. Silent-fail is the dangerous mode: your body looks right, gets a 200, and returns 0 results because the filter bound zero records instead of the ones you intended.

**How to apply:** When constructing any non-trivial request body:
1. Locate the model class by its name in `shared/corestack_external_sdk/models/` (snake_case of the class name with `.py` suffix).
2. Read `__swagger_types__` and `__attribute_map__` for the exact wire field names.
3. For response parsing, locate the response model separately — `BillingAggregationTrendResult[Array]` lives in its own file.
4. If you paraphrase into a plan, skill, or doc, cite `file:line` where the field names came from so future readers can re-verify.

This also applies when reviewing subagent output — check every example body against the actual model before accepting it.

### CoreStack Pending means running

In CoreStack's `background_jobs` MongoDB collection, `status="Pending"` stays set while the worker is actively executing the job — it is NOT the queued-waiting state. Evidence: job `69e16fa7983465481167d181` observed on 2026-04-16 with `execution_start` set, `worker_id="CostService @ cs-dev2-app-web-cus-01-vm"`, `last_log_entry` advancing, `updated_at` advancing, `status="Pending"` throughout. Log entries showed the worker processing account 9 of 11 at the time.

**Why:** Caught me assuming the job hadn't started yet during a dev2 ingestion test run when I saw `Pending` 7 minutes post-trigger. Doug corrected me in-session.

**How to apply:** To detect completion, watch `log_entries[]` for a final "processing completed" message, or poll for `ended_at` / `finished_at` fields. Don't infer running vs queued from `status`.

**In-process scripts (cwd, PYTHONPATH, venv).** When running cost tooling against dev2 from outside `bin/cost`, mind the working directory, PYTHONPATH (include the dashboost checkout), and venv activation. Prefer the API-triggered path; reach for in-process scripts only when the API doesn't expose what you need.

**Dev2 conf file.** In-process scripts that need a CoreStack config use `<corestack-conf>/cost-dev2-2403.conf` (or your local equivalent). The API path doesn't need this.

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

**Devkit test harness.** `<devkit>/cost/tests/api/` holds env files, `conftest.py`, and precedent diagnostic scripts (e.g. `diagnose_114158_preview.py`). Use these as templates rather than starting from scratch.

**Live-session tunnels.** dev2 access typically uses `localhost:4000` (API), with auxiliary ports `18088`, `1200`, `18081` for other services. If `localhost:4000` is broken, fall back to direct HTTPS for envs that support it (preview).

