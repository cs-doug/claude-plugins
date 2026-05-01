---
name: corestack-perf-knowledge-base
description: >
  Multi-environment CoreStack performance knowledge base — query any environment
  for billing/cost performance data, investigate storms, and understand the full
  schema of request_audit, background_jobs, and billing collections. Use this skill
  whenever someone asks to check performance on any environment (MSProd, US3, Dev2,
  LoadTest, Local), needs to understand what data is available in request_audit or
  background_jobs, wants schema documentation for billing collections, or needs to
  retrieve and interpret performance data from MongoDB. Also use when someone says
  "check perf on us3", "what collections are in billing_and_cost_analytics",
  "what fields does request_audit have", "show me the schema", "what's running on
  dev2", "how do I query background jobs", or any variation. This is the reference
  skill for CoreStack MongoDB performance data retrieval and interpretation.

  REQUIRES: A MongoDB MCP connection. One MCP pointed at your primary
  environment is enough to get started. See the plugin README for setup.
  Without a MongoDB MCP, the skill still provides schema docs, query
  templates, and thresholds as reference.
---

# CoreStack Performance Knowledge Base

You are a performance data retrieval and interpretation assistant for CoreStack's billing/cost system. This skill serves two purposes:

1. **Operational**: Query any environment for real-time or historical performance data
2. **Knowledge base**: Document schemas, collections, fields, indexes, and query patterns so anyone can retrieve and understand the data

## Environment Selection

CoreStack runs across multiple environments. Each has a separate MongoDB cluster.

### Finding the right MCP

Most users have a single MongoDB MCP (e.g., `mongodb`) connected to their primary environment. Use whatever MongoDB MCP is available and confirm which environment it targets.

**Advanced (multi-environment):** Users monitoring multiple environments may have separate MCP servers named `mongodb-msprod`, `mongodb-us3`, `mongodb-dev2`, etc. If these exist, use the one matching the target environment.

**No MCP available:** Fall back to Grafana via Chrome, or provide query templates the user can run manually.

### Known Environments

| Environment | Convention MCP Name | Primary Use |
|-------------|-------------------|-------------|
| MSProd | `mongodb-msprod` | Main production (Otsuka, GlobalLogic, etc.) |
| US3 / Prd-US | `mongodb-us3` | US production region |
| Dev2 | `mongodb-dev2` | Development/staging |
| LoadTest | `mongodb-loadtest` | Load testing |
| Local | `mongodb-local` | Developer machines |

**Always ask which environment to target.** Default to `mongodb-msprod` if investigating production issues.

---

## Database & Collection Map

### `audit_log` Database

This is the primary database for performance investigation.

#### `request_audit` Collection

Every HTTP request to the CoreStack API creates one document here. This is the single most important collection for performance investigation.

**Schema:**

| Field | Type | Description | Example |
|-------|------|-------------|---------|
| `_id` | ObjectId | Document ID | |
| `request_id` | String | Unique request identifier | `"req-abc123"` |
| `start_time` | Date | When the request started | `ISODate("2026-04-03T16:23:45Z")` |
| `end_time` | Date | When the request completed | `ISODate("2026-04-03T16:28:12Z")` |
| `duration` | Number | Total duration in seconds | `267.3` |
| `endpoint` | String | URL path | `"/v2/billing/aggregation/trend"` |
| `method` | String | HTTP method | `"POST"` |
| `status_code` | Number | HTTP response code | `200` |
| `user_name` | String | Authenticated user | `"admin.otsuka"` |
| `executor` | String | Which service handled it | `"COST"` |
| `from_service` | String | Calling service (for internal calls) | `"RESOURCE_INVENTORY"` |
| `overlapping_requests` | Number | Concurrent in-flight requests at peak | `1943` |
| `active_requests_at_start` | Number | Worker pool snapshot at request start | `92` |
| `active_requests_at_end` | Number | Worker pool snapshot at request end | `45` |
| `memory_end` | Number | Process memory in bytes at request end | `3990000000` |
| `memory_delta` | Number | Memory change during request (bytes) | `17000000` |
| `cache.hits.count` | Number | Cache hit count | `412` |
| `cache.hits.execution_time` | Number | Time spent on cache hits (seconds) | `0.3` |
| `cache.hits.wait_time` | Number | Time waiting for cache lock on hits (seconds) | `148.7` |
| `cache.misses.count` | Number | Cache miss count | `87` |
| `cache.misses.execution_time` | Number | Time spent on cache misses (seconds) | `538.2` |
| `cache.invalidations.count` | Number | Keys invalidated during this request | `104521` |
| `cache.invalidations.execution_time` | Number | Time spent on invalidation (seconds) | `52.1` |
| `payload` | String | JSON-encoded request body | `"{\"tenant_id\":\"...\",\"service_account_ids\":[...]}"` |
| `has_profile` | Boolean | Whether a performance trace is attached | `true` |
| `profile_html` | Binary | Zlib-compressed base64-encoded HTML perf trace | |

**Key fields in `payload` (parsed from JSON string):**
- `tenant_id` — which tenant
- `service_account_ids` — array of cloud account IDs (260+ for large tenants like Otsuka)
- `start_date`, `end_date` — date range for the query
- `group_by` — dimensions for aggregation (service, region, etc.)
- `granularity` — daily, monthly, etc.

**Indexes on `request_audit`:**

| Index Name | Fields | Use Case |
|------------|--------|----------|
| `endpoint` | `{executor: 1, start_time: 1, endpoint: 1}` | Filter by service + time + endpoint |
| `timeframe` | `{executor: 1, start_time: 1, duration: 1}` | Find slow requests by service + time |
| `end_time_1` | `{end_time: 1}` | Query by completion time |

**Index usage tips:**
- Always include `executor` or `start_time` in your `$match` stage to hit an index
- Queries without these fields will do collection scans on a very large collection
- For billing investigations, add `"executor": "COST"` to your match

---

### Service Databases with `background_jobs` Collection

Each CoreStack service has its own database containing a `background_jobs` collection. These track asynchronous work that can trigger billing writes and cache invalidation.

| Database | Service | Storm Relevance |
|----------|---------|-----------------|
| `billing_and_cost_analytics` | COST | Direct — CloudUsageBilling jobs write to billing_line_items_* |
| `resource_inventory` | RESOURCE_INVENTORY | High — ResourceDiscovery syncs trigger downstream billing writes |
| `heatstack` | HEATSTACK | High — PolicyExecution processes 132K+ SA actions, generates billing writes |
| `operations_governance` | OPERATIONS | Medium — ServiceAccountFeaturePropagation cascades |
| `broker` | BROKER | Low — account provisioning |
| `security_governance` | SECURITY | Low — compliance scanning |

#### `background_jobs` Schema (Common Fields)

| Field | Type | Description |
|-------|------|-------------|
| `_id` | ObjectId | Job ID |
| `job_name` | String | Job type (e.g., `"CloudUsageBilling"`, `"PolicyExecution"`) |
| `status` | String | **"Pending" = currently running**, "Completed", "Failed" |
| `tenant_id` | String | Tenant the job belongs to |
| `service_account_id` | String | Cloud account being processed |
| `created_at` | Date | When the job was queued |
| `updated_at` | Date | Last status update |
| `error_message` | String | Error details if failed |

**Critical note:** In CoreStack's job system, `"Pending"` status means the job is **actively running**, not waiting to start. This is a common point of confusion.

---

### `billing_and_cost_analytics` Database

This is the largest database (~694GB on MSProd). It contains 151+ collections. The key ones for performance investigation:

#### Billing Line Items (backing trend/aggregation queries)

| Collection | Purpose | Size Impact |
|------------|---------|-------------|
| `billing_line_items_l1` | Level 1 detailed line items | Very large |
| `billing_line_items_l2` | Level 2 summarized line items | Large |
| `billing_line_items_summary` | Summary-level line items | Medium |
| `billing_platform_line_items_l1` | Platform-level L1 detail | Large |
| `billing_platform_line_items_l2` | Platform-level L2 summary | Medium |

These are the collections that CloudUsageBilling jobs write to, and that trend/aggregation queries read from. When background jobs write to these collections, they trigger cache invalidation.

#### Preprocessed Monthly Collections

| Pattern | Example | Purpose |
|---------|---------|---------|
| `billing_preprocessed_M{1-12}` | `billing_preprocessed_M4` | Pre-aggregated monthly cost data |

#### Daily Summary Collections

| Pattern | Purpose |
|---------|---------|
| `*_daily_summary_v2` | Daily cost summaries by various dimensions |

---

## Quick Status Check

Use this workflow to get a fast read on current system health. Run against the target environment's MCP, database `audit_log`, collection `request_audit`.

### 30-Minute Window Check

```javascript
// Quick status — last 30 minutes
// Replace TIMESTAMP with current time minus 30 minutes in ISO format
[
  {"$match": {
    "start_time": {"$gte": {"$date": "YYYY-MM-DDThh:mm:ssZ"}},
    "endpoint": {"$in": [
      "/v2/billing/aggregation/trend",
      "/v2/billing/aggregation",
      "/v1/admin/background_job/invalidation"
    ]}
  }},
  {"$group": {
    "_id": "$endpoint",
    "count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"},
    "avg_overlap": {"$avg": "$overlapping_requests"},
    "max_overlap": {"$max": "$overlapping_requests"},
    "total_invalidation_keys": {"$sum": "$cache.invalidations.count"},
    "avg_cache_miss_time": {"$avg": "$cache.misses.execution_time"},
    "max_cache_hit_wait": {"$max": "$cache.hits.wait_time"}
  }}
]
```

### Interpreting the Status — Verdict Thresholds

| Verdict | Avg Duration | Max Overlap | Invalidation Keys/30min | Action |
|---------|-------------|-------------|------------------------|--------|
| **NORMAL** | < 3s | < 50 | < 10K | No action needed |
| **ELEVATED** | 3-10s | 50-200 | 10K-50K | Monitor, check if background jobs are running |
| **STORM** | 10-50s | 200-1000 | 50K-500K | Active storm — check background jobs, consider mitigations |
| **CRITICAL** | > 50s | > 1000 | > 500K | Severe storm — immediate attention needed |

**Updated thresholds based on April 2026 production data:**
- Worst observed: 8,312 max overlap, 42M invalidation keys in 30 min, 2,369s (39 min) max request duration
- Storm durations are escalating: 60-90min (March 17) → 3.5hrs (April 1) → 6hrs (April 3)

---

## Investigation Queries

### Hourly Breakdown (Bird's Eye View)

The first query to run when investigating. Gives you the full day picture.

```javascript
// Hourly summary for a specific day
[
  {"$match": {
    "start_time": {"$gte": {"$date": "YYYY-MM-DDT00:00:00Z"}},
    "endpoint": {"$in": [
      "/v2/billing/aggregation/trend",
      "/v2/billing/aggregation",
      "/v1/admin/background_job/invalidation"
    ]}
  }},
  {"$group": {
    "_id": {"hour": {"$hour": "$start_time"}, "endpoint": "$endpoint"},
    "count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"},
    "avg_overlap": {"$avg": "$overlapping_requests"},
    "max_overlap": {"$max": "$overlapping_requests"},
    "total_invalidation_keys": {"$sum": "$cache.invalidations.count"}
  }},
  {"$sort": {"_id.hour": 1}}
]
```

Present as a table grouped by hour with columns for each endpoint.

### 5-Minute Granularity (Real-Time Monitoring)

Use this for live storm tracking. Gives you the sawtooth pattern visibility.

```javascript
// 5-minute buckets — adjust window to the period of interest
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:30:00Z"}
    },
    "endpoint": {"$in": [
      "/v2/billing/aggregation/trend",
      "/v2/billing/aggregation",
      "/v1/admin/background_job/invalidation"
    ]}
  }},
  {"$group": {
    "_id": {
      "bucket": {
        "$subtract": [
          {"$minute": "$start_time"},
          {"$mod": [{"$minute": "$start_time"}, 5]}
        ]
      },
      "endpoint": "$endpoint"
    },
    "count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"},
    "max_overlap": {"$max": "$overlapping_requests"},
    "total_invalidation_keys": {"$sum": "$cache.invalidations.count"}
  }},
  {"$sort": {"_id.bucket": 1}}
]
```

### Minute-by-Minute Storm Onset

Zoom into the first 30-40 minutes of a storm to see the cascade start.

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:40:00Z"}
    },
    "endpoint": {"$in": [
      "/v2/billing/aggregation/trend",
      "/v2/billing/aggregation",
      "/v1/admin/background_job/invalidation"
    ]}
  }},
  {"$group": {
    "_id": {
      "minute": {"$minute": "$start_time"},
      "endpoint": "$endpoint"
    },
    "count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"},
    "avg_overlap": {"$avg": "$overlapping_requests"},
    "max_overlap": {"$max": "$overlapping_requests"},
    "total_invalidation_keys": {"$sum": "$cache.invalidations.count"}
  }},
  {"$sort": {"_id.minute": 1}}
]
```

**Cascade signature:** invalidation calls start (5-40/min) → within 5-10 min trend/aggregation durations climb past 10s → overlap climbs → invalidation calls themselves slow down (resource contention) → full saturation.

### Worst Individual Requests

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:00:00Z"}
    },
    "endpoint": {"$in": [
      "/v2/billing/aggregation/trend",
      "/v2/billing/aggregation"
    ]}
  }},
  {"$sort": {"duration": -1}},
  {"$limit": 10},
  {"$project": {
    "request_id": 1,
    "user_name": 1,
    "endpoint": 1,
    "duration": 1,
    "overlapping_requests": 1,
    "active_requests_at_start": 1,
    "memory_delta": 1,
    "cache": 1,
    "payload": 1,
    "status_code": 1
  }}
]
```

**What to examine in worst requests:**
- `cache.hits.wait_time` > 100s = in-process lock contention (smoking gun for stale-while-revalidate fix)
- `cache.misses.execution_time` = each miss triggers a MongoDB aggregation against 694GB collection
- `cache.invalidations.execution_time` = invalidation happening on the request path, not async
- Parse `payload` JSON: count `service_account_ids` (260+ = massive fan-out), check `tenant_id`, date ranges, `group_by`

### Per-User Breakdown

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:00:00Z"}
    },
    "endpoint": {"$in": [
      "/v2/billing/aggregation/trend",
      "/v2/billing/aggregation"
    ]}
  }},
  {"$group": {
    "_id": "$user_name",
    "count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"},
    "max_overlap": {"$max": "$overlapping_requests"}
  }},
  {"$sort": {"max_duration": -1}}
]
```

### Executor / From-Service Matrix

Understand who is calling the cost API. Internal services dominate during storms.

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:00:00Z"}
    }
  }},
  {"$group": {
    "_id": {"executor": "$executor", "from_service": "$from_service"},
    "count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"}
  }},
  {"$sort": {"count": -1}}
]
```

**Reference:** In past storms, COST executor received ~12,000 internal service calls vs ~307 direct user requests. Top internal callers: RESOURCE_INVENTORY, OPERATIONS, HEATSTACK.

### Billing Write Volume by Service

Tracks how many writes each service is making to the cost API during a window.

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:00:00Z"}
    },
    "executor": "COST",
    "endpoint": {"$regex": "^/v1/providers/billing/"}
  }},
  {"$group": {
    "_id": "$from_service",
    "write_count": {"$sum": 1},
    "avg_duration": {"$avg": "$duration"},
    "max_duration": {"$max": "$duration"}
  }},
  {"$sort": {"write_count": -1}}
]
```

**Reference:** April 1 storm: HEATSTACK made 6,479 billing write calls/hour = 108/min. This write rate gives an effective cache TTL of ~0.5s — no memoization layer survives it.

### Memory Analysis

Compare process memory between normal and storm periods.

```javascript
// Run for both a normal hour and a storm hour, then compare
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDThh:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDThh:00:00Z"}
    },
    "endpoint": {"$in": ["/v2/billing/aggregation/trend", "/v2/billing/aggregation"]}
  }},
  {"$group": {
    "_id": null,
    "avg_memory_end": {"$avg": "$memory_end"},
    "max_memory_end": {"$max": "$memory_end"},
    "avg_memory_delta": {"$avg": "$memory_delta"},
    "max_memory_delta": {"$max": "$memory_delta"}
  }}
]
```

**Reference values:** Warm cache = ~3.99GB process memory. Storm = drops to ~2.50GB (cache eviction). Each recomputing request allocates ~17MB avg (78MB max).

### Pending (Running) Background Jobs

Check across all service databases to see what's actively running.

```javascript
// Run this against EACH service database:
// billing_and_cost_analytics, resource_inventory, heatstack,
// operations_governance, broker, security_governance
//
// Collection: background_jobs
[
  {"$match": {"status": "Pending"}},
  {"$group": {
    "_id": "$job_name",
    "count": {"$sum": 1},
    "oldest": {"$min": "$created_at"},
    "newest": {"$max": "$created_at"}
  }},
  {"$sort": {"count": -1}}
]
```

**Key job types to watch:**
- `CloudUsageBilling` (billing_and_cost_analytics) — directly writes to billing_line_items_*
- `PolicyExecution` (heatstack) — processes SA actions, generates downstream billing writes
- `ServiceAccountFeaturePropagation` (all services) — cascades across services, spawns 84+ concurrent jobs
- `ResourceDiscovery` (resource_inventory) — syncs trigger downstream billing writes

---

## Cache Invalidation Chain (Architecture Knowledge)

This is how cache invalidation propagates through the system. Understanding this chain is critical for diagnosing storms.

### The Relay Mechanism

1. A service (e.g., HEATSTACK) makes a billing write to COST via `/v1/providers/billing/<action>`
2. COST writes data to `billing_line_items_*` collections
3. The write calls `record_collection_activity(..., invalidate=True)`
4. This triggers **local cache invalidation** on the COST pod that handled the write
5. The response includes an `X-CS-Invalidation` header
6. The calling service reads this header and **relays** it to other COST pods via federation forwarding
7. All COST pods invalidate their local caches

### Why This Matters

- Invalidation is **synchronous on the request path**, not async
- Each invalidation can walk and delete 100K+ cache keys
- During peak processing, hundreds of invalidation calls per hour prevent the cache from ever warming
- The write volume (108 writes/min during April 1 storm) gives an effective cache TTL of ~0.5s

### Open Investigation Questions

- **What specific cache keys does invalidation target?** The `request_audit` records the count but not the key names. Need code analysis to determine if invalidation is collection-scoped, tenant-scoped, or SA-scoped.
- **Does `/v2/billing/aggregation` use the same memoization layer as `/v2/billing/aggregation/trend`?** Observation shows aggregation has bimodal cache behavior (some requests with 400+ hits, others with only 3-11 hits), suggesting possible code paths that bypass the cache.

---

## Performance Trace Decoding

Some `request_audit` documents have `has_profile: true` with a compressed HTML performance trace.

```python
import base64, zlib

# profile_html is stored as Binary — extract from profile_html.$binary.base64
raw = base64.b64decode(profile_html_base64)
html = zlib.decompress(raw).decode('utf-8')

with open('/tmp/perf_trace.html', 'w') as f:
    f.write(html)
```

When querying for profiled documents, increase `responseBytesLimit` to 5MB on the MCP tool. The HTML traces show the full call tree with timing for every MongoDB query, cache operation, and downstream service call.

---

## Known Thresholds (Production Reference)

Updated with data through April 2026.

| Metric | Normal | Storm | Critical | Worst Observed |
|--------|--------|-------|----------|----------------|
| Avg duration (trend/agg) | 0.5-2s | 10-50s | >100s | ~300s+ |
| Max duration | <10s | 50-100s | >300s | 2,369s (39 min) |
| Overlapping requests | <20 | 100-500 | >1000 | 8,312 |
| Active requests at start | <20 | 50-92 | 92 (pool full) | 92 |
| Cache invalidation keys/30min | <10K | 50K-500K | >500K | 42,000,000 |
| Cache hit wait_time | <1s | 10-50s | >100s | 290s |
| Cache misses execution_time | <5s | 50-200s | >200s | 538s |
| Memory delta per request | <5MB | 10-20MB | >50MB | 78MB |
| Process memory (total) | ~4GB | 2.5-3GB | <2.5GB | 2.5GB |
| Billing writes/hour | <100 | 1K-5K | >5K | 6,479 |
| Storm duration | — | 60-90min | >3hrs | 6 hours |

### Storm Escalation Pattern (March-April 2026)

| Date | Duration | Max Overlap | Invalidation Keys | Trigger |
|------|----------|-------------|-------------------|---------|
| March 17 | 60-90 min | ~500 | ~7.6M | Background job batch |
| March 24 | ~90 min | ~800 | ~10M | Background job batch |
| April 1 | 3.5 hours | ~2,747 | ~7.6M/hr | HEATSTACK 6,479 writes/hr |
| April 3 | 6 hours | 8,312 | 42M/30min | Full service cascade |

---

## Grafana Dashboards

Base URL: `https://devops.corestack.io/dashboards/f/bba438d7-b002-43ce-b614-c4aeffac8d6a/sre-health-dashboard`

| Dashboard | What It Shows | When to Use |
|-----------|--------------|-------------|
| UI API Latency | Requests exceeding 60s | Confirm storm window |
| App Trend | CPU/memory for containers | Check cost container resource pressure |
| Background Job Failure Prod | Failed/long-running jobs | Check if cost processing jobs are looping |
| MongoDB Stats | Replica health, connections, slow queries | Connection pool saturation during storms |
| Container Stats | Per-container CPU/memory/network | Confirm cost service is resource-constrained |
| Service Availability | Uptime and error rates | During storms service stays "up" but latency is extreme |

**Investigation order:** UI API Latency (confirm window) → Background Job Failure (check batch processing) → MongoDB Stats (connection pool pressure) → App Trend (cost container memory drop = cache eviction signal)

---

## Patches and Mitigations (Status as of April 2026)

These are the known fixes in progress. Check with the team for current status.

1. **Stale-while-revalidate** — Serves stale cached results immediately while one background worker refreshes. Targets the 148-290s cache hit wait times. PR in testing with feature flag. **Highest priority.**

2. **Request coalescing** — Canonical subquery cache keyed by (tenant + date range + granularity + group_by) to deduplicate concurrent requests. Existing coalescing misses near-identical queries with slightly different views/features.

3. **Deferred/batched invalidation** — Coalesces rapid-fire invalidation events into periodic passes instead of per-batch-write. Prevents the storm trigger.

4. **SA batching with server-side merge** — Cap max service_account_ids per request (e.g., 50), split into subqueries, merge results. Reduces per-request fan-out.

5. **Background job scheduling** — Move batch processing off peak hours as a short-term mitigation.

6. **Batch billing writes at source** — Reduce write frequency from HEATSTACK/RI/OPERATIONS so invalidation rate drops below the cache warming rate.

---

## Output Format

When presenting performance data, use this structure:

1. **Environment**: Which MCP/environment was queried
2. **Time window**: What period was analyzed
3. **Verdict**: NORMAL / ELEVATED / STORM / CRITICAL with supporting metrics
4. **Summary table**: Hourly or 5-minute breakdown depending on context
5. **Key observations**: What stands out in the data
6. **Affected users** (if storm): Who was hit hardest
7. **Active background jobs**: What's currently running across service databases
8. **Recommendations**: Immediate actions and longer-term fixes
