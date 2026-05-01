---
name: sre-dashboard-index
description: >
  Comprehensive index of all CoreStack SRE-Health Grafana dashboards at devops.corestack.io,
  including every widget, filter, and URL. Use this skill whenever the user asks about SRE dashboards,
  Grafana monitoring, infrastructure health, service availability, database status, background job failures,
  API latency, container stats, alerts, or any CoreStack operational monitoring question. Also use when
  the user asks "where can I find..." or "which dashboard shows..." for any monitoring-related query.
  Even if the user doesn't mention "dashboard" explicitly — if they're asking about the health, status,
  metrics, or logs of any CoreStack environment, service, or component, this skill has the answer.
  This skill is self-healing: it can refresh its own index from the Grafana API on demand.

  REQUIRES: Chrome (built-in to Cowork) to navigate and read Grafana
  dashboards. No additional setup needed.
---

# SRE-Health Dashboard Index

This skill is a reference index of all dashboards in the CoreStack SRE-Health Grafana folder at `devops.corestack.io`. It maps user questions to the right dashboard and widget, with direct URLs.

## How to use this skill

1. **Check freshness first.** Read the `> **Last reviewed:**` line at the top of `references/full-index.md`. If it is more than 30 days old, surface this to the user before answering:
   > "Heads up — this index was last refreshed on YYYY-MM-DD (N days ago). Dashboards may have been added or renamed since. Want me to refresh it now? (Runs `refresh-index.py` against Grafana.)"
   Only block on a refresh if the user agrees. Otherwise answer from the cached index.
2. Read `references/full-index.md` for the catalog.
3. Use the **Quick Routing Guide** below to map the user's question to a dashboard.
4. If the user wants to actually view a dashboard, provide the direct URL and offer to open it in Chrome.

## Self-update — keeping the index current

When the user says "refresh the dashboard index", "this index looks stale", "are these still right?", or invokes `/refresh-sre-index`:

1. Locate the script at `references/refresh-index.py` (sibling to `full-index.md`).
2. Confirm `GRAFANA_URL` and `GRAFANA_API_KEY` are available — if not, point the user at `HANDOFF.md` for setup.
3. Run:
   ```bash
   python3 plugins/<...>/skills/sre-dashboard-index/references/refresh-index.py
   ```
4. The script will:
   - Enumerate every dashboard in the SRE-Health folder via Grafana's `/api/search` endpoint
   - Fetch each dashboard's full JSON
   - Extract widgets (panels) and filters (templating variables)
   - Diff against the existing `full-index.md` and print `ADDED / REMOVED`
   - Rewrite `full-index.md` with a fresh "Last reviewed" date
5. Surface the diff to the user — that's the actual signal of what changed in the SRE estate since the last refresh.
6. If Grafana auth fails or the folder UID has moved, fall back to manual review and update `SRE_FOLDER_UID` in the script.

**Safe to dry-run:** `python3 refresh-index.py --dry-run` exercises the rendering path with synthetic data and never touches the network. Use this to verify the script still works after a Python or Grafana version bump.

## Quick Routing Guide

| User is asking about... | Dashboard to check |
|---|---|
| Overall health / "is everything up?" | master health dashboard - all env |
| Single environment deep-dive | environment instant health dashboard (set env filter) |
| Firing alerts | Alerts Dashboard - Prd Env |
| Specific microservice health | Service Monitoring - Blackbox Exporter |
| Login page reachability / SSL certs | URL Monitoring - Blackbox Exporter |
| App server CPU/memory/disk | app trend dashboard |
| Web server resources | web trend dashboard |
| MongoDB / replica set | MongoDB Stats |
| GraphDB / JVM heap | GraphDB Stats |
| Background job failures | Background Job Failure Prod/Non Prod |
| Ontology job failures | Ontology Background Job Failure Prod/Non Prod |
| Cost processing jobs | Cost Processing - Background Jobs (Prod) |
| Slow API calls (>60s) | UI API Latency Dashboard |
| API errors | UI API Error Dashboard |
| API percentiles | UI API Percentile Dashboard Prod/Non Prod |
| Container logs | Container Log Dashboard |
| System/audit logs | Corestack Log Dashboard |
| Docker container stats | Corestack_Docker_Container_Stats |
| Kubernetes / AKS cluster | Kubernetes Dashboard - AKS |
| Power BI refresh status | powerbi report refresh stats |
| Network bandwidth | Network Utilisation trend dashboard |
| Per-process CPU/memory | Process Utilization |
| Azure Monitor VM/disk | Corestack (AzureMonitor) |
| SQS queue depth | AWS SQS |
| IR server health | IR server trend dashboard |
| Policy/compliance checks | DataSniffer |

## Grafana Base Info

- **Folder URL:** https://devops.corestack.io/dashboards/f/bba438d7-b002-43ce-b614-c4aeffac8d6a/sre-health-dashboard
- **Folder UID:** `bba438d7-b002-43ce-b614-c4aeffac8d6a` (used by `refresh-index.py`)
- **Environments:** AKS, CMP, CS-CloudOps, CS-Demo, CS-Preview, CoreStack, Dev, Dev2, Dev3, Dev5, Internal, Kyndryl, MSProd, Prd-EU, Prd-India, Prd-UAE, Prd-US
- **Monitoring stack:** Prometheus, Blackbox Exporter, Loki, Thanos, Azure Monitor
- **Infrastructure:** 3-tier (web/app/db), 3-node MongoDB replica set (db01/db02/db03)

## For full widget-level detail

Read `references/full-index.md` in this skill's directory. It contains the complete catalog with every widget name, type, and description for all dashboards.

## Handoff

See `references/HANDOFF.md` for the design rationale, how to rotate the Grafana token, and what to do if the folder structure changes.
