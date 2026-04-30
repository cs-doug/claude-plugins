# Billing-plan version request shape

Reference for composing `POST /v1/billing_plans/version/create` request bodies.
The cs-external-api gateway often accepts wrong field names silently —
missing fields take defaults, extras get dropped, the call returns 200,
and the resulting plan binds zero rows. Read this before constructing a
body from intuition.

## Required envelope

```json
{
  "definition": {"sysId": "<plan_sys_id>", "table": "BillingPlanDefinition"},
  "predecessor": {"sysId": "<existing_head_version_sys_id>"},
  "details": { "rules": [ ... ] }
}
```

- `definition` is **nested** with `sysId` and `table`. There is no
  top-level `plan_sys_id`. Omitting `table` returns 400.
- `predecessor.sysId` is required. Without it the API returns 400
  `"Predecessor version invalid/not found"`.

## Rule nesting

`details.rules[]` is two levels deep:

- **Outer entry** is a `BillingRuleRoot` and carries `scope`,
  `start_date`, `end_date`, `source_metric`, `destination_metric`, and
  an inner `rules: []`.
- **Inner entries** are `BillingRuleAllocationEqual` /
  `BillingRuleAllocationPercentage` and carry the actual `targets: []`.

`targets` does not go on `BillingRuleRoot`. Putting it there is
silently accepted and produces a no-op rule.

## Field-name traps

These are silently accepted with wrong values and produce zero matches.
Always read the SDK model class in `shared/corestack_external_sdk/models/`
before constructing.

| Construct | Right | Wrong (silent fail) |
|---|---|---|
| `QueryOperatorBinaryLogic` children | `a`, `b` | `left`, `right` |
| `QueryOperatorBinaryLogic.op` casing | `"And"`, `"Or"`, `"Xor"` | `"AND"`, `"OR"` |
| `CurrencyQueryOperator` field | `currencies` (plural) | `currency` |
| `ServiceAccountStatusQueryOperator` field | `statuses` (plural, lowercase values: `"active"`, `"not_onboarded"`) | `status`, uppercase enum names |
| `ResourceQueryTagKey` field | `tag_keys` (plural) | `tag_key` |

## `AllocationDimensionGroupingTarget` required fields

All six must be present, or the target is silently dropped:

`tenant_id`, `currency`, `dimension_id`, `dimension_name`,
`grouping_rule_id`, `grouping_rule_name`.

## Minimal working example (currency-mismatch discriminator)

INR source → USD-target test (forces the pre-fix vs post-fix discriminator
since pre-fix code stamped CC currency from `target`, post-fix from
`line_item`):

```json
{
  "details": {
    "rules": [{
      "__type": "BillingRuleRoot",
      "name": "<descriptive name>",
      "is_active": true,
      "source_metric": "raw_cost",
      "destination_metric": "dimension_true_cost",
      "start_date": "<window start>",
      "end_date": "<window end>",
      "scope": {
        "__type": "QueryOperatorBinaryLogic",
        "a": {"__type": "TenantQueryOperator", "tenant_ids": ["<source_sa.tenant_id>"]},
        "b": {"__type": "ServiceAccountQueryOperator", "service_account_ids": ["<source_sa_id>"]},
        "op": "And"
      },
      "rules": [{
        "__type": "BillingRuleAllocationEqual",
        "name": "<inner name>",
        "is_active": true,
        "start_date": "<window start>",
        "end_date": "<window end>",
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

## Promotion to head + release

After version create, promote with PATCH (not POST):

```
PATCH {BASE}/v1/billing_plans/version/{new_version_sys_id}/make_head
PATCH {BASE}/v1/billing_plans/version/{new_version_sys_id}/make_release
```

Plan-definition `is_active` is independent of version promotion. Confirm
via `GET /v1/billing_plans/{plan_sys_id}`. If it's false, the
`set_state` endpoint body shape varies by version of the API — check
`cs-external-api/resources/billing_plans.py` for the current form before
posting.

## Verification before triggering finance_daemon

Before calling `POST /v1/cost/finance_daemon/{source_sa_id}` against a
fresh version, run the scope-as-filters probe (see
`/billing-plan-scope-probe`). If the probe returns zero for the chosen
source SA in the chosen window, the run will produce nothing — fix the
scope first.
