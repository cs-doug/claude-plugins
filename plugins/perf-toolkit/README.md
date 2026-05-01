# CoreStack Perf Toolkit

Investigate billing/cost dashboard performance issues across CoreStack environments.

## What's Included

Three skills that work together:

- **billing-perf-investigator** — Step-by-step storm diagnosis playbook with query templates and known thresholds
- **corestack-perf-knowledge-base** — Schema reference for request_audit, background_jobs, and billing collections across all environments
- **sre-dashboard-index** — Maps monitoring questions to the right Grafana dashboard with direct URLs

## Getting Started

Install the plugin, then try: "check perf on msprod" or "which dashboard shows API latency?"

The **sre-dashboard-index** skill works immediately — it uses Chrome (built-in) to navigate Grafana.

The other two skills need a **MongoDB MCP connection** to query data directly. Without one, they still work as reference — you get schema docs and query templates you can run manually.

## Setting Up MongoDB MCP

You need one MongoDB MCP connection to get started. Get a connection string from your admin (read-only access is sufficient).

### 1. Open your MCP config

In Cowork: Settings > MCP Servers > Edit config

In Claude Code: `~/.claude/mcp_servers.json`

### 2. Add the MongoDB server

```json
{
  "mcpServers": {
    "mongodb": {
      "command": "npx",
      "args": ["-y", "@mongodb/mcp-server"],
      "env": {
        "MONGODB_URI": "<your-connection-string>"
      }
    }
  }
}
```

### 3. Restart and verify

Restart Cowork or Claude Code. Ask "check perf status" — if you get a status table with duration and overlap metrics, you're connected.

### Troubleshooting

- **Connection timeout** — Check VPN and network access to the MongoDB cluster
- **Auth failed** — Verify credentials in the connection string. Read-only access is sufficient.
- **No results** — Skills filter by time range + executor to hit indexes. Try a broader time window.

### Advanced: Multiple Environments

If you monitor several environments and want to switch between them in a single conversation, add one MCP server per environment:

```json
{
  "mcpServers": {
    "mongodb-msprod": {
      "command": "npx",
      "args": ["-y", "@mongodb/mcp-server"],
      "env": { "MONGODB_URI": "<msprod-uri>" }
    },
    "mongodb-us3": {
      "command": "npx",
      "args": ["-y", "@mongodb/mcp-server"],
      "env": { "MONGODB_URI": "<us3-uri>" }
    }
  }
}
```

Use the naming convention `mongodb-<env>` (e.g., `mongodb-msprod`, `mongodb-us3`, `mongodb-dev2`) so the skills can find the right connection automatically.
