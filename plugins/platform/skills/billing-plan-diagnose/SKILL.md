---
name: billing-plan-diagnose
description: Triggers when a user reports a CoreStack billing-plan (DCC — Dimension Cost Center / allocation / dimension-grouping) widget showing 0 or no series for a specific cost center or currency. Walks the 8-step playbook that separates "plan didn't apply" from "plan applied but allocated nothing" from "rows exist but filter drops them," and includes the live-repro recipe on dev2 when API-only diagnosis stalls. Use when the symptom looks like "DCC is $0" / "dimension widget empty for cost center X" / "CC currency AUD shows A$0" / "billing plan apply succeeded but no rows" / ADO 126780-class status-filter drops. Complements `billing-plan-scope-probe` (Step 2 scope probe). Not for: pure scope-match questions (use scope-probe directly).
---

# Billing Plan Diagnose

## MCP setup

This skill talks to MongoDB through Claude MCP servers configured per
environment. Configure one Mongo MCP server per environment you need to
read (commonly: `dev2`, `preview`, `us3`, `msprod`); the skill body
references them as "the dev2 Mongo MCP", "the preview Mongo MCP", etc.
Bind your local MCP names to those labels (e.g. via `claude mcp add`)
before invoking. Billing collections live in database
`billing_and_cost_analytics`.

When a user reports a cost-center / dimension-grouping widget showing zero, do
not start by reading widget code. Walk the data path from plan definition down
to the widget query and assign the failure to exactly one of:

1. Plan-apply never reached terminal success for the source SA.
2. Scope didn't match any source line items in the window.
3. Allocation produced L1 rows but the L1→L2 promotion didn't run.
4. Rows exist but stamped with the wrong currency and the `CurrencyQueryOperator`
 selector drops them.
5. Rows exist, stamped right, but the widget's status filter drops the CC SA
 (ADO 126780 class).
6. Widget query shape doesn't match stored rows (keyed on source SA instead of
 target CC, granularity/date-window off, etc.).

Each bucket has a different next action. Diagnosing the wrong bucket wastes
hours.

## Orientation (before the playbook)

- **Preview is read-only; dev2 is the live repro platform.** If the reproduction needs branch
 code running against live data, stop API-only preview diagnosis at the
 classification step and move to the **Live repro on dev2** section
 below.
- **Don't conflate "working as written" with "working as designed."** Observing that the CC SA
 carries `currency=AUD` only proves the label was written. It does not
 prove allocated billing rows exist or are correctly stamped. The
 data-path check below is what distinguishes the two.
- **`background_jobs.status="Pending"` is actively running.** Do not interpret `Pending`
 as "queued, hasn't started."
- **Don't declare API gaps from partial swagger scans.** Search `cs-external-api/codegenerator/spec/swagger.json`
 for snake_case, camelCase, and reversed word order before claiming an
 endpoint is missing.

## Environment access

- **Preview API:** `https://preview-api.corestack.io`. Direct HTTPS works;
 the `localhost:4000` tunnel is frequently broken — fall back to direct.
 Creds: `<devkit>/cost/tests/api/.env.preview`
 (`API_USERNAME`, `API_PASSWORD`). Auth via
 `POST /v1/auth/tokens` → use `token.access_token` as `X-Auth-Token`.
- **dev2 API:** `<devkit>/cost/tests/api/.env.dev2`.
- **Mongo:** see "MCP setup" above. Billing collections live in
 database `billing_and_cost_analytics`. If a Mongo MCP returns
 "configured connection string is not valid," refresh the connection
 string via your local MCP env config and reload.
- **Swagger (738 paths):** `cs-external-api/codegenerator/spec/swagger.json`
 in any module checkout.
- **SDK request/response models:**
 `shared/corestack_external_sdk/models/`. Always cite a model class when
 constructing a request body.

## The 8-step playbook

### Step 1 — Plan and rule fetch

```
GET {BASE}/v1/billing_plans/{plan_sys_id}
GET {BASE}/v1/billing_plans/version/{head_version_sys_id}
```

Capture: `is_active`, `headVersion.sysId`, `releaseVersion.sysId`,
`details.rules[0].source_metric`, `destination_metric`, `start_date`,
`end_date`, `scope` (the composite QueryOperator tree).

`history`: `GET /v1/billing_plans/{plan_sys_id}/history`.

**Reminder.** `statuses[]` on the version is per-SA **billing-sync**
status, not plan-apply progress. `get_account_execution_status` in
`cost/cost/billing_plans/actions.py` reads `service_account.get_syncer`.
So `in_progress=24, na=24` tells you nothing about whether allocation
ran.

### Step 2 — Scope reality check (does the rule match any source line items?)

Call `/billing-plan-scope-probe` — submit the rule's `scope` object as the
`filters` on `POST /v2/billing/aggregation/trend` with
`billing_source=raw_cost`, widening `service_account_ids` to the source
candidates. Non-empty totals → scope matches. Zero → scope misses;
allocation cannot produce rows even if plan-apply ran.

### Step 3 — Storage-currency probe on the source SA

```json
POST {BASE}/v2/billing/aggregation/trend
Headers: X-Auth-Token, Content-Type: application/json
Body:
{
 "start_date": "2026-04-01T00:00:00Z",
 "end_date": "2026-05-01T00:00:00Z",
 "granularity": 86400,
 "billing_source": "raw_cost",
 "service_account_ids": ["<source_sa_id>"]
}
```

Response (`BillingAggregationTrendResponse`): note `series[*].identity.currency`
is **decorative** — it does not reliably reflect the storage currency of the
underlying rows. On dev2 records stored with `currency="INR"` come back with
`identity.currency="USD"` in the response envelope. To probe actual storage
currency, issue the same trend request with a `CurrencyQueryOperator(["X"])`
filter and see which currency matches; see `/billing-plan-scope-probe`.

**Known observation (preview, 2026-04-22).** The four AUD-declared Azure
service accounts probed on preview had zero line items stored with
`currency="AUD"` — all their `raw_cost` rows match `CurrencyQueryOperator(["USD"])`
only. The UI displays `A$…` prefixed values via a declared-currency
relabel (no conversion). Record this as an observation bounded to preview
on that date; it may or may not hold elsewhere. Consequence: the post-fix
`_create_cost_center_dimension_account(..., currency=line_item.currency, ...)`
will stamp the CC with the line item's actual stored currency — so
USD-stored line items produce USD CCs, even under AUD-declared SAs. That
is why a `CurrencyQueryOperator(["AUD"])` scope filter on such rules
silently matches nothing; the scope is correct-as-written, but the
data isn't AUD-stamped. Diagnose this at the scope probe (Step 2), not
the writer.

### Step 4 — applied_versions and background_jobs (Mongo)

Use the env-matching `mongodb-*` MCP, database `billing_and_cost_analytics`
(or the identity/billing DB, inspect via `list-collections`).

```
billing_plans_applied_versions.find({
 applied_version: "<version_sys_id>"
}).sort({applied_at: -1}).limit(20)
```

Look for a row with `service_account_id = <source_sa_id>` at/after the
version's `createdOn`. If the row is missing, plan-apply never reached
per-SA terminal for that source.

```
background_jobs.find({
 ... plan_sys_id / service_account_id filters (peek schema first) ...
}).sort({updated_at: -1}).limit(10)
```

Watch:
- `status="Pending"` **with `execution_start` set and `last_log_entry`
 advancing** = actively running. Not queued-waiting.
- `status="Succeeded"` or `ended_at`/`finished_at` set = terminal success.
- `status="Failed"` with `error` payload = failure; read `error` and log
 entries.

### Step 5 — L1 / L1_SLIM / L2 row counts for the target CC

The allocation writer (`_allocate_by_adjustment_factors` in
`cost/cost/billing_plans/rules.py`) sets
`new_line_item.service_account_id = target` (the CC) and
`new_line_item.delegate_service_account_id` to the source. Therefore:

```
billing_{prefix}line_items_l2.count({
 service_account_id: ObjectId("<cc_sa_id>"),
 <rule-trace filter — schema-peek the field name>
})
```

Prefix is cluster-specific. `list-collections` to find
`billing_<prefix>_line_items_l1`, `_l1_slim`, `_l2`. The trend endpoint
reads `billing_{prefix}_line_items_l2` by default — see
`Persister.__init__` and `_select_line_items_collection` in
`cost/cost/billing/shared/persistence.py`.

Matrix of outcomes:

| L1 | L1_SLIM | L2 | Diagnosis |
|---|---|---|---|
| 0 | 0 | 0 | No allocation output. Go back to Step 2 (scope) and Step 4 (apply terminal). |
| >0 | — | 0 | Allocator wrote; promotion to L2 didn't run. File promotion-pipeline bug separately; currency fix is irrelevant to closure. |
| >0 | — | >0 | Rows exist. Go to Step 6. |

On an L2 hit, dump one sample:
`service_account_id`, `delegate_service_account_id`, `currency`,
`series`, `usage_start`, `usage_end`.

### Step 6 — Widget replay (API)

```json
POST {BASE}/v2/billing/aggregation/trend
Body:
{
 "start_date": "...",
 "end_date": "...",
 "granularity": 86400,
 "billing_source": "dimension_true_cost",
 "service_account_ids": ["<cc_sa_id>"],
 "filters": {
 "__type": "CurrencyQueryOperator",
 "currencies": ["<source_currency>"]
 }
}
```

Then repeat **without** the `filters` block. Four outcomes:

- Both empty → rows don't exist at L2 (go back to Step 5).
- Filtered empty, unfiltered non-zero → rows stamped with a different
 currency. The widget's `CurrencyQueryOperator` is a pure Mongo `$in`
 selector on the record's stored `currency` field — see
 `_handle_currencies` in `cost/cost/billing/provider/__init__.py`.
 Classify as "stamp bug at the writer" — the branch fix may be
 insufficient or not running.
- Both non-zero → widget is fine at aggregation. If the UI still shows 0,
 replay the **actual** widget call (DevTools) — granularity, date
 window, or service-account-status filter may differ.
- Filtered non-zero → fix is working; bug is elsewhere.

**`identity.currency` in the response is decorative.** It tracks the
storage currency of the underlying rows, not the currency the widget
will display. Don't use it as an assertion target.

### Step 7 — Status filter on the widget (ADO 126780 class)

If the widget request carries
`{"__type": "ServiceAccountStatusQueryOperator", "statuses": [...]}`
and the CC SA's `status` is not in that list, the SA is dropped before
the row query even runs. CC SAs are created with
`status=ServiceAccountStatus.NOT_ONBOARDED` inside
`_create_cost_center_dimension_account` in
`cost/cost/billing_plans/rules.py` (two assignments: one for the parent
dimension CC, one for the grouping-rule CC). Widget filters that assume
`ACTIVE/ONBOARDED` will drop every CC. Cross-reference ADO 126780.

Quick check:

```
GET {BASE}/v2/service_account/item/{cc_sa_id}
```

If the response shows `status: "NotOnboarded"` and the widget filters to
`[Active]`, you've found the bug.

### Step 8 — Classification

Assign exactly one bucket (see top of file). The bucket dictates the
next action:

- **(1) Plan-apply never terminal** — investigate finance-daemon /
 per-SA job failure; currency fix is a no-op until apply runs.
- **(2) Scope misses** — `scope` is misconfigured or the source SA has
 no line items in the window. Currency fix irrelevant.
- **(3) L1→L2 not promoted** — separate pipeline bug; file independently.
- **(4) Stamp wrong at writer** — the `rules.py` fix (pass
 `line_item.currency`, not `target.currency`) is the fix. Verify via
 the **Live repro on dev2** section below. Look for the
 test-discrimination pattern (unit tests that mock
 `fetch_service_account` and don't exercise
 `_create_cost_center_dimension_account` — see "Unit-test-non-discriminator"
 below).
- **(5) Widget drops CC SA by status** — frontend filter fix; cross-file
 ADO 126780.
- **(6) Widget query shape mismatch** — fix the widget; the backend is
 correct.

## Unit-test-non-discriminator pattern

`cost/tests/cost/billing_plans/test_inline_execution.py` has
`test_allocate_to_cost_center_non_usd_currency`. **It passes on branch
and on a scratch worktree with the fix reverted.** Cause: `fetch_service_account`
is mocked (around `:187-201`) to a fixed autospec that absorbs the
currency argument. A test that doesn't fail pre-fix is not a
discriminator for the fix. Check any unit test you rely on for fix
verification with:

1. Does it actually call the changed function?
 (`git stash` the fix, re-run; test must fail.)
2. If it passes pre-fix, its mocks absorb the change — it's
 documentation, not verification.

## Live repro on dev2 (when API-only diagnosis stalls)

Preview is read-only — you cannot deploy branch code there. To verify
that a branch's writer produces rows with the right currency / keys /
shape, run a live repro on dev2.

**Mutates dev2 state.** Coordinates plan-version creation,
`finance_daemon` invocation, and CC SA creation. Tag any test
plan-version with a recognizable prefix (e.g. `[REPRO-<ado_id>] …`) so
cleanup is unambiguous later.

### 1. Pick a non-USD source SA with live line items

Refresh the candidate list before relying on it:

```js
// pseudocode for dev2 Mongo MCP
find({
 database: "billing_and_cost_analytics",
 collection: "service_accounts",
 query: {currency: {"$ne": "USD"}},
 projection: {_id: 1, name: 1, currency: 1, tenant_id: 1}
})
```

Confirm the chosen SA still has rows in the target window:

```js
count({
 database: "billing_and_cost_analytics",
 collection: "billing_<prefix>_line_items_l2",
 query: {
 service_account_id: ObjectId("<source_sa_id>"),
 usage_start: {"$gte": ISODate("<window start>"),
 "$lt": ISODate("<window end>")}
 }
})
```

If zero, widen the window or pick a different SA. `finance_daemon`
allocates; it does not ingest raw billing — it cannot backfill an SA
with no line items.

### 2. Compose the plan version

Highest-signal test is a **currency mismatch** between the source line
item and the target's declared currency. Pre-fix code stamped CC
currency from `target`; post-fix from `line_item`. Forcing a mismatch
makes the two paths produce different observable outputs (new CC
created vs existing CC reused).

The full request-body shape, field-name traps, and a minimal working
example live in `_shared/billing-plan-version-shape.md`. The cheap path
is to GET the existing head version, copy its `details` block, mutate
the leaves you want to change, and POST it as a new version with
`predecessor.sysId = <existing_head_version_sys_id>`. Promote with
`PATCH …/make_head` and `PATCH …/make_release`.

### 3. Confirm scope before triggering the daemon

Run `/billing-plan-scope-probe` against the new version's scope. If
scope-as-filters returns zero on the source SA in the chosen window,
the daemon run will produce nothing regardless of allocator
correctness. Fix the scope first.

### 4. Trigger finance_daemon

```
POST {BASE}/v1/cost/finance_daemon/{source_sa_id}
Body:
{
 "backfill_month_start": "<MM-YYYY>",
 "backfill_month_end": "<MM-YYYY>"
}
```

Window format is `MM-YYYY`, not `YYYY-MM`. Note the dispatched
`BackgroundJobPayloadForCloudUsageBilling` job id from the 200
response.

### 5. Watch the job

```js
find({
 database: "billing_and_cost_analytics",
 collection: "background_jobs",
 query: {"_id": ObjectId("<job_id>")},
 projection: {status: 1, execution_start: 1, last_log_entry: 1,
 ended_at: 1, finished_at: 1, error: 1}
})
```

`status="Pending"` with `execution_start` set and `last_log_entry`
advancing → running, keep polling. `Succeeded` / `ended_at` /
`finished_at` → terminal success. `Failed` with `error` populated →
read the error and the log entries; the repro stalls here until fixed.

### 6. Verification chain

**(a) CC SA creation.** CC service accounts live in
`heatstack.service_account_details`, not in
`billing_and_cost_analytics.service_accounts` (which is empty on dev2).

```js
find({
 database: "heatstack",
 collection: "service_account_details",
 query: {
 name: {"$regex": "^CostCenter_<dimension>(_.*)?$"},
 created_at: {"$gte": <job_start_time>}
 },
 projection: {name: 1, currency: 1, status: 1, created_at: 1,
 native_details: 1, tenant_id: 1, parent_id: 1}
})
```

Post-fix expectation: new CC SAs stamped with
`currency=<source_line_item_currency>`, `status="NotOnboarded"`. If a
new USD CC appeared under an INR source, the fix did not reach the
SA-creation path — investigate `_create_cost_center_dimension_account`
in `cost/cost/billing_plans/rules.py` and its callers (the `equal_allocation`,
`percentage_allocation`, `proportional_to_*_allocation` family inside
`BillingRuleExecutor`).

**(b) L1 rows (authoritative for the writer).** L2 promotion may lag;
L1 is what the allocator wrote.

```js
find({
 database: "billing_and_cost_analytics",
 collection: "billing_<prefix>_line_items_l1",
 query: {service_account_id: ObjectId("<new_cc_sa_id>")},
 projection: {service_account_id: 1, delegate_service_account_id: 1,
 currency: 1, series: 1, usage_start: 1, usage_end: 1},
 limit: 5
})
```

Expected: rows keyed on the new CC SA, `delegate_service_account_id`
pointing at the source, `currency` matching the source line item.

**(c) L2 rows (post-promotion).**

```js
count({
 database: "billing_and_cost_analytics",
 collection: "billing_<prefix>_line_items_l2",
 query: {service_account_id: ObjectId("<new_cc_sa_id>")}
})
```

Until promotion runs, `/v2/billing/aggregation/trend` against the new
CC returns empty even though the writer succeeded.

**(d) API reflection (post-promotion).**

```json
POST {BASE}/v2/billing/aggregation/trend
Body:
{
 "start_date": "<window start>",
 "end_date": "<window end>",
 "granularity": 86400,
 "billing_source": "dimension_true_cost",
 "service_account_ids": ["<new_cc_sa_id>"],
 "filters": {"__type": "CurrencyQueryOperator",
 "currencies": ["<source_currency>"]}
}
```

Expected: non-zero totals. Repeat without `filters` — both should be
non-zero if the writer stamped correctly.

### 7. Outcome matrix

| Observation | Diagnosis |
|---|---|
| New CC SA with source currency; L1 rows stamped source currency | Post-fix writer correct. Close fix branch with dev2 evidence. |
| Existing USD CC reused; all allocation landed on USD CC | Pre-fix behavior — fix not deployed or not reached on this path. |
| New CC SA correct currency, but L1 rows stamped a different currency | Fix reached SA metadata; sibling writer still stamps wrong. Investigate `_allocate_by_adjustment_factors` and the `_clone_adjusted_line` / `_distribute_evenly*` writers in the same file. |
| No new CC SA, no new L1 rows, scope probe passed | Plan-apply didn't reach the writer. Inspect `background_jobs.error` and `billing_plans_applied_versions` for the source SA. |
| New L1 rows correct currency; L2 empty indefinitely | Promotion pipeline bug — independent of the currency fix; file separately. |

## Key code pointers

Grep by name. Line numbers drift; function names don't.

- `cost/cost/billing_plans/rules.py`
  - `BillingRuleExecutor._allocate_by_adjustment_factors` — only path
    that emits `dimension_true_cost` rows. Sets
    `service_account_id = target` (CC) and
    `delegate_service_account_id = source` on the new line item.
  - `BillingRuleExecutor._create_cost_center_dimension_account` —
    creates CC SAs with `status=NOT_ONBOARDED`. Currency-fix site:
    pass `line_item.currency`, not `target.currency`.
  - `BillingRuleExecutor.equal_allocation`,
    `percentage_allocation`, `proportional_to_spend_allocation`,
    `proportional_to_platform_spend_allocation`,
    `proportional_to_total_spend_allocation`,
    `proportional_to_service_categories_allocation*` — call sites for
    `_allocate_by_adjustment_factors`. If currency stamp is wrong only
    on some allocation flavors, look here.
- `cost/cost/billing_plans/actions.py`
  - `get_account_execution_status` — `statuses[]` reads per-SA
    billing-sync via `service_account.get_syncer`. Not plan-apply
    progress.
- `cost/cost/billing/shared/persistence.py`
  - `Persister.__init__` and `_select_line_items_collection` —
    trend endpoint resolves `billing_{prefix}_line_items_l2` by
    default.
- `cost/cost/billing/provider/__init__.py`
  - `_handle_service_account_statuses` — `$in` allowlist on
    `service_account_id`. Drops SAs whose status isn't in the request's
    `statuses[]`.
  - `_handle_currencies` — `$in` on stored `currency`. **Selector, not
    converter.** Doesn't translate AUD→USD.
- `shared/corestack_external_sdk/models/`
  - `billing_aggregation_trend_request.py` — canonical request shape.
  - `query_operator_binary_logic.py` — `op` takes `"And"`/`"Or"`/`"Xor"`
    (capitalized); children are `a`/`b` (not `left`/`right`).

## See also

- **`/billing-plan-scope-probe`** — Step 2 tool: submit a rule's scope
  as `filters` to see if it matches source line items.
- **`_shared/billing-plan-version-shape.md`** — request-body shape and
  field-name traps for plan-version creation (used by Live repro
  step 2).

