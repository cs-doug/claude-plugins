# Collection Catalog

## billing_and_cost_analytics Database (~694GB on MSProd)

151+ collections. This catalog covers the ones relevant to performance investigation.

### Core Billing Collections (Read by trend/aggregation queries)

| Collection | Description | Written By |
|------------|-------------|------------|
| `billing_line_items_l1` | Detailed Level 1 line items — individual cost records | CloudUsageBilling jobs |
| `billing_line_items_l2` | Level 2 summarized line items — grouped by service/region | CloudUsageBilling jobs |
| `billing_line_items_summary` | Summary-level rollups | CloudUsageBilling jobs |
| `billing_platform_line_items_l1` | Platform-specific L1 detail (AWS, Azure, GCP) | CloudUsageBilling jobs |
| `billing_platform_line_items_l2` | Platform-specific L2 summary | CloudUsageBilling jobs |

These are the primary collections backing `/v2/billing/aggregation/trend` and `/v2/billing/aggregation` queries. Writes to these collections trigger cache invalidation via `record_collection_activity`.

### Preprocessed Monthly Collections

| Pattern | Description |
|---------|-------------|
| `billing_preprocessed_M1` through `billing_preprocessed_M12` | Pre-aggregated monthly cost data. M1 = January, M12 = December. Used to speed up multi-month queries. |

### Daily Summary Collections

| Pattern | Description |
|---------|-------------|
| `*_daily_summary_v2` | Daily cost summaries broken out by various dimensions. Multiple collections follow this naming pattern. |

### Background Jobs

| Collection | Description |
|------------|-------------|
| `background_jobs` | Job execution tracking for COST service. Key job: `CloudUsageBilling`. |

---

## audit_log Database

| Collection | Description |
|------------|-------------|
| `request_audit` | One document per HTTP request. Primary collection for performance investigation. See SKILL.md for full schema. |

---

## Service Databases (background_jobs only)

Each of these databases contains a `background_jobs` collection with the same schema.

| Database | Service | Key Job Types |
|----------|---------|---------------|
| `resource_inventory` | RESOURCE_INVENTORY | `ResourceDiscovery`, `ServiceAccountFeaturePropagation` |
| `heatstack` | HEATSTACK | `PolicyExecution`, `ServiceAccountFeaturePropagation` |
| `operations_governance` | OPERATIONS | `ServiceAccountFeaturePropagation` |
| `broker` | BROKER | Account provisioning jobs |
| `security_governance` | SECURITY | Compliance scanning jobs |

---

## How to Discover Collections

To list all collections in any database on any environment:

```
MCP: mongodb-{environment}
Tool: list-collections
Database: {database_name}
```

To get the schema of any collection:

```
MCP: mongodb-{environment}
Tool: collection-schema
Database: {database_name}
Collection: {collection_name}
```

To check collection size:

```
MCP: mongodb-{environment}
Tool: collection-storage-size
Database: {database_name}
Collection: {collection_name}
```
