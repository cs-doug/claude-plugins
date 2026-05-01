# MCP Environment Guide

## Available MCP Connections

Each CoreStack environment has a dedicated MongoDB MCP server. All support the same set of tools.

| MCP Name | Environment | Typical Use |
|----------|-------------|-------------|
| `mongodb-msprod` | MS Production | Main production. Otsuka, GlobalLogic, Enabled Labs, etc. Largest dataset. |
| `mongodb-us3` | US3 Production | US production region. Separate replica set. |
| `mongodb-dev2` | Dev2 | Development and staging. Smaller data, safe for experimentation. |
| `mongodb-loadtest` | Load Test | Synthetic data for load testing. |
| `mongodb-local` | Local | Developer local environments. |

## Available MCP Tools

All MongoDB MCPs expose these tools (prefixed with `mcp__mongodb-{env}__`):

### Read Operations
| Tool | Purpose |
|------|---------|
| `list-databases` | List all databases |
| `list-collections` | List collections in a database |
| `collection-schema` | Get schema for a collection |
| `collection-indexes` | List indexes on a collection |
| `collection-storage-size` | Get collection size on disk |
| `db-stats` | Database-level statistics |
| `find` | Query documents with filter, projection, sort, limit |
| `aggregate` | Run aggregation pipelines |
| `count` | Count documents matching a filter |
| `explain` | Get query execution plan |
| `export` | Export query results |

### Write Operations (Use with caution)
| Tool | Purpose |
|------|---------|
| `insert-many` | Insert documents |
| `update-many` | Update documents matching filter |
| `delete-many` | Delete documents matching filter |
| `create-index` | Create an index |
| `drop-index` | Drop an index |
| `create-collection` | Create a new collection |
| `drop-collection` | Drop a collection |
| `rename-collection` | Rename a collection |
| `drop-database` | Drop a database |

### Utility
| Tool | Purpose |
|------|---------|
| `connect` | Test/establish connection |
| `mongodb-logs` | View MongoDB server logs |
| `search-knowledge` | Search knowledge sources |
| `list-knowledge-sources` | List available knowledge sources |

## Common Query Patterns

### Using `find`
```
Database: audit_log
Collection: request_audit
Filter: {"start_time": {"$gte": {"$date": "2026-04-03T16:00:00Z"}}, "endpoint": "/v2/billing/aggregation/trend"}
Sort: {"duration": -1}
Limit: 10
```

### Using `aggregate`
```
Database: audit_log
Collection: request_audit
Pipeline: [{"$match": {...}}, {"$group": {...}}, {"$sort": {...}}]
```

### Using `count`
```
Database: audit_log
Collection: request_audit
Filter: {"start_time": {"$gte": {"$date": "2026-04-03T16:00:00Z"}}, "status": "Pending"}
```

## Tips

- **Always specify a time range** in queries against `request_audit` — the collection is very large
- **Include `executor` in $match** to leverage the compound indexes
- **For large result sets**, use `aggregate` with `$limit` instead of `find` — better memory control
- **Increase `responseBytesLimit`** to 5MB when querying documents with `profile_html`
- **Timeouts**: Queries spanning multiple days may timeout. Narrow to single-day windows.
