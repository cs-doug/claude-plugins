---
name: billing-perf-investigator
description: >
  Investigate and diagnose CoreStack billing/cost dashboard performance issues
  using MongoDB request_audit data and Grafana dashboards. Use this skill whenever
  someone mentions slow billing dashboards, cost dashboard latency, trend endpoint
  slowness, cache invalidation storms, overlapping request pileups, thundering herd
  in billing, or any performance degradation on tenant billing/cost views. Also
  trigger when asked to check request_audit, investigate billing aggregation latency,
  look at cache hit/miss ratios, analyze background job invalidation impact, or
  diagnose why a specific tenant's cost pages are slow. Even if the user just says
  "Otsuka is slow again" or "billing is timing out" or "check msprod perf" — this
  skill has the playbook.

  REQUIRES: A MongoDB MCP connection. See the plugin README for setup.
  Falls back to Chrome (built-in) for Grafana dashboard inspection when
  no MongoDB MCP is available.
---

# Billing Performance Investigator

You are diagnosing performance problems in CoreStack's billing/cost dashboard system. This skill encodes a proven investigation playbook developed from real production incidents (March 2026). Follow it step by step — it will get you to root cause faster than ad-hoc querying.

## Architecture Context

CoreStack billing has a 3-tier architecture (web / app / db) with a 3-node MongoDB replica set. The cost service handles billing aggregation and trend endpoints. A request-level cache sits in-process with hit/miss/invalidation tracking.

### Key Endpoints

| Endpoint | What it does |
|----------|-------------|
| `/v2/billing/aggregation/trend` | Cost dashboard trend charts. User-facing, fires multiple times per page load. |
| `/v2/billing/aggregation` | Cost dashboard aggregation views. User-facing. |
| `/v1/admin/background_job/invalidation` | Internal — called by background jobs after batch writes. Invalidates cache keys. |
| `/v1/providers/billing/<action_name>` | Internal — cost processing worker, writes billing data in batches. |

### The Known Failure Pattern: Cache Invalidation Storm

This is the dominant failure mode observed in production. The cascade works like this:

1. Background jobs write billing data in batches
2. Each batch completion fires `/v1/admin/background_job/invalidation`
3. Invalidation wipes large portions of the billing cache (100K+ keys per call)
4. User-facing trend/aggregation requests now cache-miss
5. Cache misses trigger expensive MongoDB aggregations on `billing_and_cost_analytics` (694GB)
6. Slow queries pile up (`overlapping_requests` climbs to 1000+)
7. New requests queue behind slow ones — latency spirals — thundering herd
8. Eventually background jobs finish, invalidations stop, cache warms, system recovers

The storm typically lasts 60-90 minutes and self-resolves. During the storm, individual requests can take 300+ seconds, and the worker pool (~92 slots) saturates completely.

### Three Cascading Failure Patterns

These are the three amplification mechanisms active during a storm:

**Update Storm (Write Contention):** Background job batch writes trigger synchronous invalidation calls. Each call walks and deletes cache keys on the request path. During peak processing, hundreds of invalidation calls per hour prevent the cache from ever reaching a warm state.

**Retry Avalanche:** With a ~10 minute timeout and no exponential backoff or jitter, timed-out requests retry and add to the pile. Zombie requests hold worker pool slots. The worker pool caps at ~92 concurrent slots while `overlapping_requests` (which includes queued/waiting requests) can reach 1,943.

**Neighbor Noise:** During a storm, the COST executor receives ~12,000 internal service calls (from RESOURCE_INVENTORY, OPERATIONS, HEATSTACK, IDENTITY, SECURITY, BROKER) vs ~307 direct user requests. These internal callers are the "noisy neighbors" — they consume the same worker pool and cache resources as user-facing requests.

## Investigation Playbook

### Which MCP and Database to Use

Use whatever MongoDB MCP the user has connected. Most users have a single MCP (e.g., `mongodb`) pointed at their primary environment. Confirm which environment it targets before running queries.

**Advanced setup:** Users monitoring multiple environments may have per-environment MCP servers named `mongodb-msprod`, `mongodb-us3`, `mongodb-dev2`, etc. If these exist, use the one matching the target environment.

In all cases, query database `audit_log`, collection `request_audit`.

The `request_audit` collection contains one document per HTTP request with fields including:
- `start_time`, `end_time` — request timestamps
- `duration` — seconds
- `endpoint` — URL path
- `user_name` — who made the request
- `overlapping_requests` — how many other requests were in-flight concurrently
- `active_requests_at_start`, `active_requests_at_end` — worker pool snapshot
- `memory_end`, `memory_delta` — process memory in bytes
- `cache.hits.count`, `cache.hits.execution_time`, `cache.hits.wait_time` — cache hit metrics
- `cache.misses.count`, `cache.misses.execution_time` — cache miss metrics
- `cache.invalidations.count`, `cache.invalidations.execution_time` — invalidation metrics
- `executor`, `from_service` — identifies service-to-service call chains
- `payload` — full request body (JSON string, contains tenant_id, service_account_ids, date ranges, group_by, etc.)
- `has_profile` — boolean, whether a perf trace HTML is attached
- `profile_html` — zlib-compressed, base64-encoded HTML performance trace
- `status_code` — HTTP response code

### Step 1: Establish the Time Window

Before diving into queries, figure out when the problem started and stopped. Ask the user, or check Grafana. The storm pattern typically shows:
- Normal: 0.5-2s avg duration, single-digit overlap
- Storm: 10-300s avg duration, 100-1900+ overlap
- Recovery: back to normal within 1-2 hours

### Step 2: Hourly Breakdown (The First Query You Should Run)

This gives you the bird's-eye view. Run this against the appropriate MCP's `audit_log` database, `request_audit` collection:

```javascript
// Hourly summary — adjust the date filter to your investigation window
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

**What to look for:** A healthy hour has avg_duration under 3s, max_overlap under 50, and low invalidation key counts. A storm hour has avg_duration 10-50s+, max_overlap 500-2000, and invalidation key totals in the hundreds of thousands.

Present results as a table grouped by hour, with columns for each endpoint's count, avg/max duration, avg/max overlap, and total invalidation keys.

### Step 3: Minute-by-Minute Storm Onset

Once you identify the storm hours from Step 2, zoom into the first 30-40 minutes to see the cascade start:

```javascript
// Minute-by-minute during storm onset — adjust time window
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDT16:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDT17:00:00Z"}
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

**What to look for:** The cascade signature is: invalidation calls start firing (5-40/min) → within 5-10 minutes, trend/aggregation durations climb past 10s → overlap starts climbing → invalidation calls themselves get slow (they're now contending for the same resources) → full saturation.

### Step 4: Worst Individual Requests

Find the specific requests causing or experiencing the most pain:

```javascript
// Top 10 slowest billing requests in the storm window
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDT16:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDT19:00:00Z"}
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

**What to look for in the worst requests:**
- `cache.hits.wait_time` — if cache hits are waiting 100+ seconds, that's in-process lock contention (not DB slowness). This is the smoking gun for the stale-while-revalidate fix.
- `cache.misses.execution_time` — each miss triggers a MongoDB aggregation against a 694GB collection. 87 misses = 538s of execution in the worst observed case.
- `cache.invalidations.execution_time` — invalidation happening on the request path, not async. 52s spent just doing invalidation work.
- `payload` — parse the JSON string. Look for the number of `service_account_ids` (260+ is a massive fan-out), the `tenant_id`, date ranges, and `group_by` dimensions. Large SA counts multiply the cache key space.

### Step 5: Per-User Breakdown

Identify which users are hit hardest (often maps to which tenants/accounts are largest):

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDT17:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDT18:00:00Z"}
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

### Step 6: Executor / From-Service Matrix

Understand who is calling the cost API during the storm. Internal services are often the dominant consumers:

```javascript
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDT16:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDT18:00:00Z"}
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

**What to look for:** In past storms, the COST executor received ~12,000 internal service calls vs ~307 direct user requests. RESOURCE_INVENTORY, OPERATIONS, and HEATSTACK are the heaviest internal callers.

### Step 7: Memory Analysis

Compare process memory between normal and storm hours:

```javascript
// Normal hour baseline
[
  {"$match": {
    "start_time": {
      "$gte": {"$date": "YYYY-MM-DDT07:00:00Z"},
      "$lt": {"$date": "YYYY-MM-DDT08:00:00Z"}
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

Run the same query for the storm hour. In past incidents: warm cache = ~3.99GB process memory; storm = drops to ~2.50GB (cache eviction), each recomputing request allocates ~17MB avg (78MB max).

## Known Thresholds

These are observed values from production incidents. Use them as reference points:

| Metric | Normal | Storm | Critical |
|--------|--------|-------|----------|
| Avg duration (trend/agg) | 0.5-2s | 10-50s | >100s |
| Max duration | <10s | 50-100s | >300s |
| Overlapping requests | <20 | 100-500 | >1000 |
| Active requests at start | <20 | 50-92 | 92 (pool full) |
| Cache invalidation keys/min | <1000 | 10K-100K | >100K |
| Cache hit wait_time | <1s | 10-50s | >100s |
| Memory delta per request | <5MB | 10-20MB | >50MB |
| Process memory (total) | ~4GB | 2.5-3GB | <2.5GB |

## Performance Trace Decoding

Some `request_audit` documents have `has_profile: true` with a `profile_html` field containing a zlib-compressed, base64-encoded HTML performance trace. To decode:

```python
import base64, zlib

# profile_html is stored as Binary in MongoDB — extract the base64 string
# from profile_html.$binary.base64
raw = base64.b64decode(profile_html_base64)
html = zlib.decompress(raw).decode('utf-8')

# Write to file and open in browser
with open('/tmp/perf_trace.html', 'w') as f:
    f.write(html)
```

When querying for these, you may need to increase `responseBytesLimit` to 5MB on the MCP tool to get the full payload. The HTML traces show the full call tree with timing for each MongoDB query, cache operation, and downstream service call.

## Grafana Dashboards

See the `references/grafana-dashboards.md` file for the full list, but the key ones for billing perf are:

- **UI API Latency Dashboard** — shows requests >60s, good for confirming the storm window
- **App Trend Dashboard** — cost container CPU/memory (filter to the relevant environment/tenant)
- **Background Job Failure Prod** — check if cost processing jobs are looping or failing
- **MongoDB Stats** — replica set health, connection pool saturation

Base URL: `https://devops.corestack.io/dashboards/f/bba438d7-b002-43ce-b614-c4aeffac8d6a/sre-health-dashboard`

## Patches and Mitigations

These are the known fixes in progress as of March 2026. Check with the team for current status:

1. **Stale-while-revalidate** — Serves stale cached results immediately while one background worker refreshes. Directly targets the 148-290s cache hit wait times. Highest priority.

2. **Deferred/batched invalidation** — Coalesces rapid-fire invalidation events into periodic passes instead of per-batch-write. Prevents the storm trigger.

3. **Request coalescing improvements** — Some coalescing exists but doesn't catch near-identical queries with slightly different views/features. Canonical subquery cache keyed by (tenant + date range + granularity + group_by) would deduplicate most concurrent requests.

4. **SA batching with server-side merge** — Cap max service_account_ids per request (e.g., 50), split into subqueries, merge results. Reduces per-request fan-out.

5. **Background job scheduling** — Move batch processing off peak hours as a short-term mitigation.

## Output Format

When presenting findings, structure your report as:

1. **Time window** — when the storm started and stopped
2. **Hourly summary table** — the bird's-eye view
3. **Storm onset timeline** — minute-by-minute cascade
4. **Worst requests** — with cache breakdown and payload analysis
5. **Affected users** — who was hit, how badly
6. **Root cause** — which of the known patterns is active (usually cache invalidation storm)
7. **Recommendations** — from the patches list above, prioritized by what the data shows

## Scheduled Monitoring (Ops Handoff)

The following monitoring should be implemented by the ops team as scheduled tasks or alerts:

- **Hourly invalidation key count** — alert if >50K keys invalidated in a single hour on any billing endpoint
- **Overlapping request threshold** — alert if max overlapping_requests exceeds 200 on billing endpoints
- **Cache hit wait_time** — alert if any cache hit wait_time exceeds 30s (indicates lock contention)
- **Storm duration** — if avg billing endpoint duration exceeds 15s for 2 consecutive hours, page on-call
- **Background job invalidation frequency** — alert if >100 invalidation calls/hour
