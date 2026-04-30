---
name: billing-plan-diagnose
description: Triggers when a user reports a CoreStack billing-plan (DCC / cost-center / allocation / dimension-grouping) widget showing 0 or no series for a specific cost center or currency. Walks through the 8-step playbook that separates "plan didn't apply" from "plan applied but allocated nothing" from "rows exist but filter drops them." Use when the symptom looks like "DCC is $0" / "dimension widget empty for cost center X" / "CC currency AUD shows A$0" / "billing plan not producing output". Complements `billing-plan-scope-probe` (scope-match probe) and `billing-plan-dev2-repro` (live repro).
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
 classification step and move to `/billing-plan-dev2-repro`.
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
status, not plan-apply progress. Cite `cost/cost/billing_plans/actions.py:225-241`
(`get_account_execution_status` reads `service_account.get_syncer`). So
`in_progress=24, na=24` tells you nothing about whether allocation ran.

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

The allocation writer at `cost/cost/billing_plans/rules.py:830` sets
`new_line_item.service_account_id = target` (the CC). `:832` sets
`delegate_service_account_id` to the source. Therefore:

```
billing_{prefix}line_items_l2.count({
 service_account_id: ObjectId("<cc_sa_id>"),
 <rule-trace filter — schema-peek the field name>
})
```

Prefix is cluster-specific. `list-collections` to find
`billing_<prefix>_line_items_l1`, `_l1_slim`, `_l2`. Cite
`cost/cost/billing/shared/persistence.py:1198` — trend endpoint reads
`billing_{prefix}line_items_l2` by default.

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
 selector on the record's stored `currency` field
 (`cost/cost/billing/provider/__init__.py:615-620`). Classify as
 "stamp bug at the writer" — the branch fix may be insufficient or not
 running.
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
`status=ServiceAccountStatus.NOT_ONBOARDED`
(`cost/cost/billing_plans/rules.py:2280`, `:2306`). Widget filters that
assume `ACTIVE/ONBOARDED` will drop every CC. Cross-reference ADO
126780.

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
 `/billing-plan-dev2-repro`. Look for the test-discrimination pattern
 (unit tests that mock `fetch_service_account` and don't exercise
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

## Key code pointers

Grep by name before citing line numbers — they drift.

- `cost/cost/billing_plans/rules.py`
 - `:830` — `new_line_item.service_account_id = target` (allocation writer keys on target CC).
 - `:832` — `new_line_item.delegate_service_account_id = line_item.delegate_service_account_id or line_item.service_account_id`.
 - `:2239-2319` — `_create_cost_center_dimension_account` (the fix site).
 - CC SAs created with `status=ServiceAccountStatus.NOT_ONBOARDED` inside `_create_cost_center_dimension_account` (grep for `ServiceAccountStatus.NOT_ONBOARDED` in that function; lines drift but there are two assignments — one for the parent dimension CC and one for the grouping-rule CC).
 - `_allocate_by_adjustment_factors` (around `:764`) and writers 1660-1840 — only path that emits `dimension_true_cost` rows.
- `cost/cost/billing_plans/actions.py:225-241` — `get_account_execution_status`: `statuses[]` is per-SA billing-sync, not plan-apply.
- `cost/cost/billing/shared/persistence.py:1198` — trend endpoint resolves `billing_{prefix}line_items_l2`.
- `cost/cost/billing/provider/__init__.py:305-316` — `_handle_service_account_statuses` → `$in` on `service_account_id` via allowlist.
- `cost/cost/billing/provider/__init__.py:615-620` — `_handle_currencies` → `$in` on stored `currency`. **Selector, not converter.**
- `shared/corestack_external_sdk/models/billing_aggregation_trend_request.py` — canonical request shape.
- `shared/corestack_external_sdk/models/query_operator_binary_logic.py` — `__type: QueryOperatorBinaryLogic`, `op` takes `"And"`/`"Or"`/`"Xor"` (not `AND`/`OR`/`XOR`).

## See also

- **`/billing-plan-scope-probe`** — Step 2 tool: submit a rule's scope as
 `filters` to see if it matches source line items.
- **`/billing-plan-dev2-repro`** — Step 4-7 verification path when
 preview is exhausted: stand up a live repro on dev2 with a non-USD
 source SA, trigger `finance_daemon`, verify CC creation + allocation
 + currency stamp under branch code.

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

### CoreStack Pending means running

In CoreStack's `background_jobs` MongoDB collection, `status="Pending"` stays set while the worker is actively executing the job — it is NOT the queued-waiting state. Evidence: job `69e16fa7983465481167d181` observed on 2026-04-16 with `execution_start` set, `worker_id="CostService @ cs-dev2-app-web-cus-01-vm"`, `last_log_entry` advancing, `updated_at` advancing, `status="Pending"` throughout. Log entries showed the worker processing account 9 of 11 at the time.

**Why:** Caught me assuming the job hadn't started yet during a dev2 ingestion test run when I saw `Pending` 7 minutes post-trigger. Doug corrected me in-session.

**How to apply:** To detect completion, watch `log_entries[]` for a final "processing completed" message, or poll for `ended_at` / `finished_at` fields. Don't infer running vs queued from `status`.

### Don't declare API gaps as absolutes from a partial swagger scan

Do not write a plan that frames endpoints as "gaps" / "doesn't exist publicly" based on a narrow swagger grep. Claims like "no `/v1/account_masters/*` endpoint" cause the user to push back because the right path was `/v1/master_accounts/*` all along (and `applied_version` state lives inside `billing_plans/version/{id}.statuses`, not at a separate URL).

**Why:** Bad gap-claims poison the plan — they lead to unnecessary dev2 stand-up, unneeded DB queries, or phantom blockers. The user reads them and has to correct the same mistake every time.

**How to apply:** Before the plan declares *any* API gap:
1. Search swagger for at least three naming variants (`snake_case`, `camelCase`, reversed word order like `account_master` ↔ `master_account`).
2. Scan by tag, not only by path substring (swagger paths tagged `BillingPlanDefinitions` / `BillingPlanDefinitionVersions` expose the full lifecycle even when path strings don't contain obvious keywords).
3. Check whether the data is embedded in a sibling object (e.g., per-SA apply status lives on the plan version, not a separate `applied_versions` path).
4. Only declare a gap when all of the above turn up nothing. If unsure, write "haven't located yet" not "doesn't exist."

The CoreStack external API catalogues 738 paths in `cs-external-api/codegenerator/spec/swagger.json`; treat that as the authoritative source before making negative claims.

