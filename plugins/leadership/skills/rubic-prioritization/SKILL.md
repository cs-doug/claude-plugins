---
name: rubic-prioritization
description: Score CoreStack feature requests against the Prioritization Rubric v3 by pulling data from HubSpot and Azure DevOps, computing the weighted Priority Score, and writing results back to ADO. Use this skill whenever a PM wants to score a feature, prioritize a backlog item, evaluate a Sales/CS request, or run the prioritization rubric on a specific ADO Feature. Also trigger on phrases like "score this feature", "prioritize feature 12345", "run the rubric", "what's the priority score for", "evaluate this feature request", or "score the backlog". Trigger even when the user only says "score Feature 12345" or pastes an ADO work item URL — this is the skill for any prioritization scoring task.
---

# CoreStack Feature Prioritization Agent

## Purpose

Automate the CoreStack Prioritization Rubric v3 scoring for ADO Feature work items. The agent pulls data from HubSpot (via HubSpot MCP) and Azure DevOps (via ADO MCP), auto-scores the data-heavy dimensions, collects manual scores for judgment dimensions, computes the weighted Priority Score, and writes everything back to the ADO Feature.

## When to Use

- PM asks to score a specific ADO Feature ("Score Feature 12345")
- Sales or CS has submitted a feature request and needs rubric scoring
- Re-scoring stale features (flagged by the 60-day rule)
- Validating a manually scored feature by running the agent in parallel

## Required Inputs

**Minimum:**
- ADO Feature Work Item ID

**Required on the ADO Feature before running:**
- `Linked HubSpot Deal ID` (string custom field)
- OR `Linked HubSpot Company ID` if no deal yet (for pre-sales feature requests)

If neither is present, stop and ask the PM to populate one before proceeding.

## Scoring Split (v1)

The agent handles 4 dimensions + 1 modifier automatically. The remaining 4 dimensions + 1 modifier are read from manual ADO field values the PM enters before triggering the agent.

### Auto-scored by agent

| Dimension | Weight | Source |
|---|---|---|
| Revenue Impact | 20% | HubSpot Deal |
| Strategic Customer & Market Value | 20% | HubSpot Company |
| Partner & Ecosystem Readiness | 10% | HubSpot Deal/Company (suggest + PM confirms) |
| Winnable Market Expansion | 5% | HubSpot pipeline search |
| Time Sensitivity (modifier) | — | HubSpot Deal close date |

### Manual — read from ADO fields

| Dimension | Weight | ADO Field |
|---|---|---|
| Delivery Readiness — Internal | 15% | `Delivery Readiness` |
| Current Customer Obligation | 20% | `Current Customer Obligation` |
| Upside vs. Downside Quotient | 5% | `Upside vs Downside` |
| Platform Leverage & Reuse | 5% | `Platform Leverage` |
| Scoring Confidence (modifier) | — | `Scoring Confidence` |

If any manual field is empty, the agent computes a **partial score** and flags the missing fields to the PM — it does not guess.

## Execution Flow

### Step 1 — Read the ADO Feature

Run the fetch script to pull the full work item into a local JSON file:
```bash
python3 plugins/leadership/scripts/ado_fetch_workitems.py \
  --id <FEATURE_ID> \
  --output feature_<FEATURE_ID>.json
```

Read `feature_<FEATURE_ID>.json` and extract from the `item` key:
- `title` (`System.Title`)
- `description` (`System.Description`)
- `linked_hubspot_deal_id` → mapped from `Custom.LinkedHubSpotDealId`
- `linked_hubspot_company_id` → mapped from `Custom.LinkedHubSpotCompanyId`
- `delivery_readiness` → mapped from `Custom.DeliveryReadiness`
- `current_customer_obligation` → mapped from `Custom.CurrentCustomerObligation`
- `upside_vs_downside` → mapped from `Custom.UpsideVsDownside`
- `platform_leverage` → mapped from `Custom.PlatformLeverage`
- `scoring_confidence` → mapped from `Custom.ScoringConfidence`
- `original_estimate` (`Microsoft.VSTS.Scheduling.OriginalEstimate`, for context only)

**Stop conditions:**
- If `linked_hubspot_deal_id` AND `linked_hubspot_company_id` are both `null` → tell PM to link a deal/company and stop.
- If all 4 manual dimensions are `null` → compute auto-scores only, tell PM which manual fields to fill, and stop before writing Priority Score.

### Step 2 — Pull HubSpot Deal

**IMPORTANT: Use exact HubSpot property names below.** These were validated against the live CoreStack HubSpot account (Account ID 6778574). Do not substitute "probability" for `hs_deal_stage_probability` or "product_interest" for `product`.

Call:
```
hubspot:search_crm_objects(
  objectType="deals",
  filterGroups=[{filters:[{propertyName:"hs_object_id", operator:"EQ", value:<DEAL_ID>}]}],
  properties=["amount","hs_arr","hs_projected_amount","hs_deal_stage_probability","hs_forecast_probability","closedate","dealstage","associated_partner","product"]
)
```

**Field name map (critical — don't get these wrong):**

| Agent concept | HubSpot property name | Notes |
|---|---|---|
| Deal amount | `amount` | Standard |
| Annual recurring revenue | `hs_arr` | Standard |
| Projected / weighted amount | `hs_projected_amount` | Standard. Fallback when amount is empty |
| Close probability | `hs_deal_stage_probability` | Standard. NOT `probability` — that name does not exist |
| Manual probability override | `hs_forecast_probability` | Use when `hs_deal_stage_probability` appears to be the default stage value |
| Close date | `closedate` | Standard |
| Deal stage | `dealstage` | Enumeration — see Dealstage Handling below |
| Partner on deal | `associated_partner` | String. NOT `partner_name`. Empty or literal `"Not Applicable"` = no partner |
| Product line(s) | `product` | Semicolon-delimited multi-value. NOT `product_interest` — see Multi-value Product Handling below |

Also fetch the associated company. Use `search_crm_objects` with an association filter:

```
hubspot:search_crm_objects(
  objectType="companies",
  filterGroups=[{
    associatedWith:[{objectType:"deals", operator:"EQUAL", objectIdValues:[<DEAL_ID>]}]
  }],
  properties=["name","industry","annualrevenue","hs_is_target_account","hs_ideal_customer_profile","advocacy_rank__c","strategic_category__c","type_of_partner"]
)
```

**Company field name map:**

| Agent concept | HubSpot property name | Notes |
|---|---|---|
| Company name | `name` | Standard |
| Industry | `industry` | Enumeration — see Industry Taxonomy Mapping below |
| Annual revenue | `annualrevenue` | Standard, in USD |
| Strategic logo flag | `hs_is_target_account` | Boolean. Standard HubSpot ABM field. NOT `strategic_logo_flag` |
| Logo tier | `hs_ideal_customer_profile` | Values `tier_1` / `tier_2` / `tier_3`. NOT `logo_tier`. Standard HubSpot field |
| Reference customer proxy | `advocacy_rank__c` | Enumeration. NOT a boolean `reference_customer_flag` — see Reference Customer Proxy below |
| Strategic segment | `strategic_category__c` | Values Strategic / Enterprise / MidMarket / SMB. Bonus signal |
| Partner relationship | `type_of_partner` | Used as Partner Readiness proxy until dedicated `partner_tier` property is created — see Partner Readiness Mapping below |

## Multi-value Product Handling

The `product` field is an **enumeration that supports semicolon-delimited multi-values**. Real examples from live data:
- `"FinOps"` (single)
- `"Graphion;FinOps"` (two products)
- `"FinOps + SecOps + CloudOps + WAF Assessments + FinOps Assessment"` (bundle value — treat as single enum value, not split)

**Parsing rule:**
1. Split by `;` first to get individual product tokens
2. Trim whitespace on each token
3. Treat bundle labels like `"FinOps + SecOps + CloudOps"` as-is — do NOT split on `+` (the `+` is part of the bundle enum value itself)
4. The full valid value set is: FinOps, SecOps, CloudOps, Graphion, CLaaS, Professional Services, CAF Workshop, WAF Assessment, FinOps Assessment, plus bundle combinations

**For Winnable Market Expansion (Step 6):**
- If the source deal has multiple products, run a separate pipeline search for each and **union the deal IDs** (deduplicate by `hs_object_id`) before counting.
- Example: source deal `product = "Graphion;FinOps"` → search for deals matching Graphion OR FinOps → deduplicate → count.

## Dealstage Handling

The `dealstage` field has **40+ possible values across multiple legacy pipelines** in the CoreStack HubSpot instance. The agent must treat closed states as a known set, not just `"closedlost"` / `"closedwon"`.

**Closed-WON stage IDs (exclude from expansion count):**
- `closedwon`
- `1248699039` (label: Closed Won)
- `1248697463` (label: Closed Won)
- `74046487` (label: Won)
- `"Won"` (legacy)

**Closed-LOST stage IDs (exclude from expansion count):**
- `closedlost`
- `1248699040` (label: Closed Lost)
- `1248697464` (label: Closed Lost)
- `74046488` (label: Lost)
- `"Lost"` (legacy)

**Closed-NO-OPP stage IDs (exclude from expansion count):**
- `1248699041` (label: Closed No Opp)
- `1248697465` (label: Close No Opp)

**Other terminal states to exclude:**
- `"Rejected"`, `2495290`, `74133834`, `1248697466` ("Please assign to proper deal stage")

**Implementation:** Maintain a `CLOSED_OR_INVALID_STAGES` constant in the skill with the full set above. Expansion search filter must be `dealstage NOT IN <CLOSED_OR_INVALID_STAGES>`.

**Maintenance note:** If HubSpot admin adds new pipelines or renames stages, this set must be updated. Run `HubSpot:get_properties(objectType="deals", propertyNames=["dealstage"])` quarterly to refresh.

## Industry Taxonomy Mapping

The `industry` property has values from **two merged taxonomies** in CoreStack's HubSpot:

1. **Lowercase / human-readable** (e.g., `"Energy / Utilities"`, `"Hospitals / Health Care"`, `"Financial Software"`)
2. **UPPERCASE / LinkedIn-style codes** (e.g., `"OIL_ENERGY"`, `"HOSPITAL_HEALTH_CARE"`, `"FINANCIAL_SERVICES"`)

Both exist in live data. The agent's "priority industry = +1 signal" rule (FSI, Healthcare, Government, Energy) must match both.

**Priority industry mapping table:**

| Priority bucket | Matches both of these value sets |
|---|---|
| **Financial Services** | `"Financial Software"`, `"Lending & Brokerage"`, `"Credit Cards & Transaction Processing"`, `"Health Insurance"`, `FINANCIAL_SERVICES`, `BANKING`, `CAPITAL_MARKETS`, `INVESTMENT_BANKING`, `INVESTMENT_MANAGEMENT`, `INSURANCE`, `VENTURE_CAPITAL_PRIVATE_EQUITY` |
| **Healthcare** | `"Hospitals / Health Care"`, `"Healthcare Software"`, `HOSPITAL_HEALTH_CARE`, `MEDICAL_DEVICES`, `MEDICAL_PRACTICE`, `MENTAL_HEALTH_CARE`, `PHARMACEUTICALS`, `BIOTECHNOLOGY`, `HEALTH_WELLNESS_AND_FITNESS`, `ALTERNATIVE_MEDICINE`, `VETERINARY` |
| **Government** | `"Federal"`, `"State"`, `GOVERNMENT_ADMINISTRATION`, `GOVERNMENT_RELATIONS`, `MILITARY`, `DEFENSE_SPACE`, `LAW_ENFORCEMENT`, `LEGISLATIVE_OFFICE`, `JUDICIARY`, `PUBLIC_POLICY`, `PUBLIC_SAFETY` |
| **Energy** | `"Energy / Utilities"`, `"Oil & Gas"`, `OIL_ENERGY`, `UTILITIES`, `RENEWABLES_ENVIRONMENT`, `MINING_METALS` |

**Implementation:** Normalize each match to case-insensitive comparison on the full value string. If the deal's `industry` value is in ANY of the four buckets above, add +1 to the Strategic Value signal score.

## Reference Customer Proxy

CoreStack's HubSpot does not currently have a dedicated `reference_customer_flag` boolean. Use `advocacy_rank__c` as the proxy until a dedicated field is added:

| `advocacy_rank__c` value | Treat as Reference Customer? |
|---|---|
| Champion | Yes → +1 Strategic Value signal |
| Vocal | Yes → +1 Strategic Value signal |
| Intermediate | No |
| Neophyte | No |
| Not active | No |
| (empty) | No |

**Rationale annotation:** When scoring uses this proxy, note in the rationale: *"Reference Customer proxied from advocacy_rank__c = [value]."*

## Partner Readiness Mapping (v1 — using `type_of_partner` as proxy)

CoreStack's HubSpot does not have a dedicated `partner_tier` (Platinum/Gold/Silver) property yet. The `type_of_partner` field mixes three axes (partner vs. direct, segment, lifecycle state) so the mapping is imperfect. Use the table below for v1 and flag the feature for PM confirmation.

| `type_of_partner` value | Partner Readiness Score | Reasoning |
|---|---|---|
| Strategic - Partner | 5 | Proven strategic partner relationship |
| Federal - Partner | 4 | Specialized partner with federal certification |
| Managed - Partner | 3 | Active managed partner, moderate engagement |
| Growth | 3 | Active relationship, capability depends on specifics |
| Steady State | 3 | Mature relationship |
| New | 2 | Partner identified, readiness unproven |
| Strategic - Customer / Managed - Customer | 1 | Direct deal, no partner involved |
| Unmanaged / Churn / Others / (empty) | 1 | No viable partner path |

**Always flag Partner Readiness as "PM confirm" in the rationale** — the field conflates too many concepts to trust the auto-score alone. When the dedicated `partner_tier` custom property is created (v2), replace this mapping.

### Step 3 — Auto-score Revenue Impact (20%)

**Probability value format:** HubSpot returns `hs_deal_stage_probability` as a **decimal between 0 and 1** (e.g., `"0.05"` = 5%, `"0.80"` = 80%), not a percentage. Multiply by 100 only if you need to display it — keep it as a fraction for the math below.

Compute `Expected Value = deal.amount × deal.hs_deal_stage_probability`.

**Fallback chain when fields are missing:**
1. If `amount` is empty, use `hs_projected_amount` (which is already amount × probability — use it directly as Expected Value).
2. If `hs_deal_stage_probability` appears to be the default stage value and Sales has entered a custom `hs_forecast_probability`, prefer `hs_forecast_probability`.
3. If both `amount` and `hs_projected_amount` are empty, score Revenue Impact = 1 with rationale noting incomplete data.

Bucket:

| Score | Expected Value Range (USD) |
|---|---|
| 5 | > $500K |
| 4 | $150K – $500K |
| 3 | $50K – $150K |
| 2 | $10K – $50K |
| 1 | < $10K or unknown |

Record rationale: *"Revenue Impact = [X]. HubSpot amount $[amount] × [probability × 100]% probability = expected value $[ev]."*

**Note:** Dollar bands are v1 placeholders. Calibrate against CoreStack's actual closed-won deal distribution during pilot.

### Step 4 — Auto-score Strategic Customer & Market Value (20%)

Signal weights (applied to associated company):

| Signal | HubSpot Field & Value | Points |
|---|---|---|
| Strategic / target account | `hs_is_target_account = true` | +2 |
| Logo tier — Tier 1 | `hs_ideal_customer_profile = "tier_1"` | +2 |
| Logo tier — Tier 2 | `hs_ideal_customer_profile = "tier_2"` | +1 |
| Reference customer (proxy) | `advocacy_rank__c IN ("Champion","Vocal")` | +1 |
| Priority industry | `industry` matches Financial Services / Healthcare / Government / Energy buckets (see Industry Taxonomy Mapping) | +1 |
| Large enterprise | `annualrevenue > 1000000000` (> $1B USD) | +1 |
| Strategic segment | `strategic_category__c = "Strategic"` | +1 |

Sum points, bucket to 1–5:

| Total Points | Score |
|---|---|
| 0 | 1 |
| 1 | 2 |
| 2 – 3 | 3 |
| 4 – 5 | 4 |
| 6 or more | 5 |

Record rationale: *"Strategic Value = [X]. Signals matched: [list]. (Reference customer proxied from advocacy_rank__c = [value])."*

### Step 5 — Auto-score Partner & Ecosystem Readiness (10%)

Use the Partner Readiness Mapping defined earlier (see `type_of_partner` → score table).

**Decision logic:**
1. If `associated_partner` on the Deal is empty or equals `"Not Applicable"` → Score = 1, rationale: "No partner associated with deal."
2. Else, look up the associated company's `type_of_partner` and apply the mapping table.
3. If `type_of_partner` is empty but `associated_partner` is set → Score = 2, rationale: "Partner set on deal but type_of_partner missing on company — PM to confirm."

**Always flag this dimension as "PM confirm"** in the rationale. The `type_of_partner` field conflates partner relationship, segment, and lifecycle — it's a v1 proxy, not a precise signal. Replace with `partner_tier` when that dedicated property is added.

### Step 6 — Auto-score Winnable Market Expansion (5%)

Parse the source deal's `product` value per the Multi-value Product Handling rule above. For each parsed product token, run a pipeline search:

```
hubspot:search_crm_objects(
  objectType="deals",
  filterGroups=[{
    filters:[
      {propertyName:"product", operator:"CONTAINS_TOKEN", value:"<product_token>"},
      {propertyName:"dealstage", operator:"NOT_IN", values:<CLOSED_OR_INVALID_STAGES>}
    ]
  }],
  properties=["dealname","dealstage"],
  limit=200
)
```

**Deduplicate** the union of deal IDs across all product-token searches (a deal with `"FinOps;Graphion"` should count once, not twice).

Subtract 1 from the count so the source deal itself isn't counted.

Count the unique matches:

| Score | Open Deals with Matching Product |
|---|---|
| 5 | > 20 |
| 4 | 10 – 20 |
| 3 | 5 – 9 |
| 2 | 2 – 4 |
| 1 | 0 – 1 |

Record rationale: *"Winnable Market Expansion = [X]. Source deal product: [products]. [N] other open deals in HubSpot pipeline match at least one product token (excluding closed stages)."*

### Step 7 — Auto-compute Time Sensitivity modifier

- `deal.closedate - today() ≤ 30 days` → **Urgent**
- `30 < days ≤ 90` → **Time-Bound**
- Else → **Standard**

### Step 8 — Read manual dimensions from ADO

Use the values extracted in Step 1. If any are empty:
- Stop before computing Priority Score
- Report to PM which fields are missing
- Still write the auto-scored dimensions and Time Sensitivity back to ADO so that work isn't lost

### Step 9 — Compute Priority Score

```
Priority Score =
  (Revenue_Impact          × 0.20) +
  (Delivery_Readiness      × 0.15) +
  (Partner_Readiness       × 0.10) +
  (Customer_Obligation     × 0.20) +
  (Strategic_Value         × 0.20) +
  (Upside_vs_Downside      × 0.05) +
  (Platform_Leverage       × 0.05) +
  (Winnable_Expansion      × 0.05)
```

Round to 1 decimal place.

### Step 10 — Assign Priority Tier

| Priority Score | Tier |
|---|---|
| 4.0 – 5.0 | Prioritize Now |
| 3.2 – 3.9 | Pursue with Conditions |
| 2.4 – 3.1 | Selective / Needs Proof |
| Below 2.4 | Deprioritize |

**Override rule:** If `Time Sensitivity = Urgent`, prepend "⚡ URGENT REVIEW — " to the tier label regardless of score.

### Step 11 — Write back to ADO

Update the scoring fields via the ADO MCP tool:
```
mcp__azure-devops__update_work_item(
  workItemId=<FEATURE_ID>,
  operations=[
    { op: "add", path: "/fields/Custom.RevenueImpact",           value: <score> },
    { op: "add", path: "/fields/Custom.StrategicMarketValue",    value: <score> },
    { op: "add", path: "/fields/Custom.PartnerReadiness",        value: <score> },
    { op: "add", path: "/fields/Custom.WinnableMarketExpansion", value: <score> },
    { op: "add", path: "/fields/Custom.TimeSensitivity",         value: <flag>  },
    { op: "add", path: "/fields/Custom.PriorityScore",           value: <score> },
    { op: "add", path: "/fields/Custom.PriorityTier",            value: <tier>  },
    { op: "add", path: "/fields/Custom.LastScoredDate",          value: <today ISO> },
    { op: "add", path: "/fields/Custom.ScoredBy",                value: "corestack-feature-prioritization-agent-v1" }
  ]
)
```

Then add the full rationale as a work item comment using the script:
```bash
python3 plugins/leadership/scripts/ado_add_comment.py \
  --id <FEATURE_ID> \
  --text "<formatted rationale block>"

# Or write the rationale to a file first and pass it via --file:
python3 plugins/leadership/scripts/ado_add_comment.py \
  --id <FEATURE_ID> \
  --file rationale_<FEATURE_ID>.txt
```

### Step 12 — Report to PM in chat

Output a concise summary:
- Final Priority Score + Tier (with urgent flag if applicable)
- Per-dimension breakdown (auto + manual side by side)
- Any fields that need PM confirmation (Partner Readiness always, plus any dimension = 1 or 5 without a rationale)
- Links to the updated ADO work item

## Output Format

```
📊 Priority Score for Feature #12345: "Azure Cost Anomaly Auto-Remediation"

PRIORITY SCORE: 3.8 / 5.0
PRIORITY TIER: Pursue with Conditions
TIME SENSITIVITY: ⚡ Urgent (18 days to close date)

━━━ Dimension Breakdown ━━━

Auto-scored (from HubSpot):
  Revenue Impact              4/5  (20%)  Expected value $320K
  Strategic Market Value      5/5  (20%)  Tier 1 logo + reference + FSI
  Partner Readiness           3/5  (10%)  Partner set, confirm feature capability
  Winnable Market Expansion   4/5  ( 5%)  12 open deals with matching interest

Manual (from ADO):
  Delivery Readiness          3/5  (15%)
  Current Customer Obligation 4/5  (20%)
  Upside vs Downside          4/5  ( 5%)
  Platform Leverage           3/5  ( 5%)

Scoring Confidence: High

━━━ Action Items ━━━
⚠ PM confirm: Partner Readiness (auto-suggested 3, needs feature-specific validation)
⚠ Urgent review required: 18 days to deal close

ADO Feature updated: https://dev.azure.com/corestack/_workitems/edit/12345
```

## Guardrails

1. **Never overwrite a manual dimension score.** If `Custom.RevenueImpact` is already populated and `ScoredBy != "corestack-feature-prioritization-agent-v1"`, treat it as a PM override and preserve it — add a comment noting the agent would have scored it differently.
2. **Require rationale for 1s and 5s.** If any auto-scored dimension is 1 or 5, generate a draft rationale and flag for PM review.
3. **Partial scoring is allowed.** Missing manual fields do not block auto-scoring; they just prevent final Priority Score calculation.
4. **Never guess HubSpot data.** If `amount` AND `hs_projected_amount` are both null, score Revenue Impact = 1 with rationale "Revenue data incomplete in HubSpot — PM to update deal or manually score."
5. **Always write to ADO Discussion tab.** The rationale comment is the audit trail. Never silently update without a comment.
6. **Stop on missing linkage.** No HubSpot Deal ID = no run. Do not attempt to fuzzy-match by customer name in v1.

## Known Limitations (v1)

- **Totango not integrated** — Current Customer Obligation must be scored manually until Totango connector is added in v2.
- **Pendo not consulted** — usage signals not yet part of scoring.
- **Partner Readiness uses `type_of_partner` as proxy** — the field conflates partner relationship, account segment, and lifecycle. Create dedicated `partner_tier` (Platinum/Gold/Silver) custom property in HubSpot to replace.
- **Reference Customer uses `advocacy_rank__c` as proxy** — works as a signal but not a precise reference-willingness flag. Create dedicated `is_reference_customer` boolean to replace.
- **Dealstage exclusion list is maintained manually** — legacy pipelines still carry stage IDs with non-obvious closed states. Refresh quarterly via `get_properties`.
- **No re-scoring scheduler** — staleness check (60-day rule) is not automated; PM must trigger re-scoring manually.
- **Single-scorer mode only** — the "two independent scorers reconcile" rubric rule is not enforced.

## Version

v1.3 — 2026-04-23
- `ado_fetch_workitems.py`: added 7 rubric custom fields to FIELDS and normalize() — LinkedHubSpotDealId, LinkedHubSpotCompanyId, DeliveryReadiness, CurrentCustomerObligation, UpsideVsDownside, PlatformLeverage, ScoringConfidence.
- Step 11: replaced non-existent `ado:add_comment` with `ado_add_comment.py` script (azure-devops SDK `wit_client.add_comment`). Update-work-item call now uses correct `mcp__azure-devops__update_work_item` tool name with JSON Patch format.

v1.2 — 2026-04-23
- Step 1 updated to use `ado_fetch_workitems.py --id <FEATURE_ID>` instead of ADO MCP `get_work_item`. Output JSON key is `item`; field names match the script's normalized keys.

v1.1 — 2026-04-23
- Field names corrected against live CoreStack HubSpot instance (Account 6778574).
- Added Multi-value Product Handling, Dealstage Handling (40+ legacy stage IDs), Industry Taxonomy Mapping (merged dual taxonomy), Reference Customer Proxy via `advocacy_rank__c`, Partner Readiness Mapping via `type_of_partner`.
- Flagged fields to replace in v2 when dedicated properties are added: `partner_tier` (Platinum/Gold/Silver), `is_reference_customer` (boolean).

v1.0 — 2026-04-22
- Initial draft.
