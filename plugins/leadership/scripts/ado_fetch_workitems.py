#!/usr/bin/env python3
"""
ado_fetch_workitems.py — Fetch Azure DevOps work items (Features, User Stories, Tasks)
and export them as a hierarchical JSON file.

Usage:
    # Fetch a single work item by ID (e.g. for rubric scoring):
    python3 scripts/ado_fetch_workitems.py --id 12345 [--output feature_12345.json]

    # Fetch all work items (with optional filters):
    python3 scripts/ado_fetch_workitems.py [--project name] [--output file.json]
                                            [--iteration path] [--area path] [--state state]

Auth (env vars):
    AZURE_DEVOPS_ORG_URL          e.g. https://dev.azure.com/myorg
    AZURE_PERSONAL_ACCESS_TOKEN   PAT with Work Items read scope
    AZURE_DEVOPS_PROJECT          Default project name
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

try:
    from azure.devops.connection import Connection
    from azure.devops.v7_1.work_item_tracking.models import Wiql
    from msrest.authentication import BasicAuthentication
except ImportError:
    print("ERROR: azure-devops package not installed.")
    print("Run: pip install azure-devops")
    sys.exit(1)

FIELDS = [
    "System.Id",
    "System.Title",
    "System.WorkItemType",
    "System.State",
    "System.AssignedTo",
    "System.AreaPath",
    "System.IterationPath",
    "System.Description",
    "System.CreatedDate",
    "System.ChangedDate",
    "System.Tags",
    "System.Parent",
    "Microsoft.VSTS.Common.Priority",
    "Microsoft.VSTS.Scheduling.StoryPoints",
    "Microsoft.VSTS.Scheduling.OriginalEstimate",
    "Microsoft.VSTS.Scheduling.RemainingWork",
    "Microsoft.VSTS.Scheduling.CompletedWork",
    "Microsoft.VSTS.Common.AcceptanceCriteria",
    "Custom.Bundle",
    # Rubric-prioritization scoring fields
    "Custom.HubsportRefId",
    "Custom.RevenueImpact",
    "Custom.PartnerandEcosystemReadiness",
    "Custom.StrategicCustomerandMarketValue",
    "Custom.WinnableMarketExpansion",
    "Custom.DeliveryReadiness",
    "Custom.CurrentCustomerObligation",
    "Custom.UpsidevsDownsideQuotient",
    "Custom.PlatformLeverageandReuse",
    "Custom.TimeSensitivity",
    "Custom.ScoringConfidence",
    "Custom.PriorityScore"
]

BATCH_SIZE = 200


def _str(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _display_name(identity):
    """Extract display name string from an ADO identity object or plain string."""
    if identity is None:
        return None
    if hasattr(identity, "display_name"):
        return identity.display_name
    return str(identity)


def normalize(wi):
    f = wi.fields
    return {
        "id": wi.id,
        "type": f.get("System.WorkItemType"),
        "title": f.get("System.Title"),
        "state": f.get("System.State"),
        "assigned_to": _display_name(f.get("System.AssignedTo")),
        "area_path": f.get("System.AreaPath"),
        "iteration_path": f.get("System.IterationPath"),
        "description": f.get("System.Description"),
        "created_date": _str(f.get("System.CreatedDate")),
        "changed_date": _str(f.get("System.ChangedDate")),
        "tags": f.get("System.Tags"),
        "parent_id": f.get("System.Parent"),
        "priority": f.get("Microsoft.VSTS.Common.Priority"),
        "story_points": f.get("Microsoft.VSTS.Scheduling.StoryPoints"),
        "original_estimate": f.get("Microsoft.VSTS.Scheduling.OriginalEstimate"),
        "remaining_work": f.get("Microsoft.VSTS.Scheduling.RemainingWork"),
        "completed_work": f.get("Microsoft.VSTS.Scheduling.CompletedWork"),
        "acceptance_criteria": f.get("Microsoft.VSTS.Common.AcceptanceCriteria"),
        "bundle": f.get("Custom.Bundle"),
        # Rubric-prioritization scoring fields
        "hubspot_ref_id": f.get("Custom.HubsportRefId"),
        "revenue_impact": f.get("Custom.RevenueImpact"),
        "partner_and_ecosystem_readiness": f.get("Custom.PartnerandEcosystemReadiness"),
        "strategic_customer_and_market_value": f.get("Custom.StrategicCustomerandMarketValue"),
        "winnable_market_expansion": f.get("Custom.WinnableMarketExpansion"),
        "delivery_readiness": f.get("Custom.DeliveryReadiness"),
        "current_customer_obligation": f.get("Custom.CurrentCustomerObligation"),
        "upside_vs_downside": f.get("Custom.UpsidevsDownsideQuotient"),
        "platform_leverage": f.get("Custom.PlatformLeverageandReuse"),
        "time_sensitivity": f.get("Custom.TimeSensitivity"),
        "scoring_confidence": f.get("Custom.ScoringConfidence"),
        "priority_score": f.get("Custom.PriorityScore"),
    }


def build_wiql(project, iteration=None, area=None, state=None):
    conditions = [
        f"[System.TeamProject] = '{project}'",
        "[System.WorkItemType] IN ('Feature', 'User Story', 'Task')",
    ]
    if iteration:
        conditions.append(f"[System.IterationPath] UNDER '{iteration}'")
    if area:
        conditions.append(f"[System.AreaPath] UNDER '{area}'")
    if state:
        conditions.append(f"[System.State] = '{state}'")
    where = " AND ".join(conditions)
    return f"SELECT [System.Id] FROM WorkItems WHERE {where} ORDER BY [System.WorkItemType], [System.Id]"


def fetch_all(wit_client, ids):
    items = []
    for i in range(0, len(ids), BATCH_SIZE):
        batch = ids[i : i + BATCH_SIZE]
        results = wit_client.get_work_items(batch, fields=FIELDS)
        items.extend(results)
    return items


def build_hierarchy(items):
    features = {}
    stories = {}
    tasks = {}

    for item in items:
        wi_type = item["type"]
        if wi_type == "Feature":
            item["stories"] = []
            features[item["id"]] = item
        elif wi_type == "User Story":
            item["tasks"] = []
            stories[item["id"]] = item
        elif wi_type == "Task":
            tasks[item["id"]] = item

    orphaned_stories = []
    for story in stories.values():
        parent = story.get("parent_id")
        if parent and parent in features:
            features[parent]["stories"].append(story)
        else:
            orphaned_stories.append(story)

    orphaned_tasks = []
    for task in tasks.values():
        parent = task.get("parent_id")
        if parent and parent in stories:
            stories[parent]["tasks"].append(task)
        else:
            orphaned_tasks.append(task)

    return list(features.values()), orphaned_stories, orphaned_tasks


def fetch_single(wit_client, work_item_id):
    try:
        wi = wit_client.get_work_item(work_item_id, fields=FIELDS)
    except Exception as e:
        print(f"ERROR: Could not fetch work item {work_item_id} — {e}")
        sys.exit(1)
    return normalize(wi)


def main():
    parser = argparse.ArgumentParser(description="Fetch Azure DevOps work items to JSON")
    parser.add_argument("--id", type=int, help="Fetch a single work item by ID")
    parser.add_argument("--project", help="ADO project name")
    parser.add_argument("--output", default="ado_workitems.json", help="Output JSON file path")
    parser.add_argument("--iteration", help="Filter by iteration path (UNDER match)")
    parser.add_argument("--area", help="Filter by area path (UNDER match)")
    parser.add_argument("--state", help="Filter by state (e.g. Active, Closed)")
    args = parser.parse_args()

    org_url = os.environ.get("AZURE_DEVOPS_ORG_URL")
    pat = os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN")
    project = args.project or os.environ.get("AZURE_DEVOPS_PROJECT")

    if not org_url:
        print("ERROR: AZURE_DEVOPS_ORG_URL environment variable not set")
        sys.exit(1)
    if not pat:
        print("ERROR: AZURE_PERSONAL_ACCESS_TOKEN environment variable not set")
        sys.exit(1)

    credentials = BasicAuthentication("", pat)
    connection = Connection(base_url=org_url, creds=credentials)
    wit_client = connection.clients.get_work_item_tracking_client()

    if args.id:
        print(f"Fetching work item {args.id}...")
        item = fetch_single(wit_client, args.id)
        output = {
            "metadata": {
                "org_url": org_url,
                "project": project,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "filters": {"id": args.id},
                "totals": {
                    "features": 1 if item["type"] == "Feature" else 0,
                    "stories": 1 if item["type"] == "User Story" else 0,
                    "tasks": 1 if item["type"] == "Task" else 0,
                },
            },
            "item": item,
        }
        try:
            with open(args.output, "w", encoding="utf-8") as fh:
                json.dump(output, fh, indent=2, default=str)
        except Exception as e:
            print(f"ERROR: Could not write output file — {e}")
            sys.exit(1)
        print(f"Fetched {item['type']} #{item['id']}: {item['title']}")
        print(f"Output written to: {args.output}")
        return

    if not project:
        print("ERROR: --project not provided and AZURE_DEVOPS_PROJECT env var not set")
        sys.exit(1)

    print(f"Querying work items in project '{project}'...")
    wiql = build_wiql(project, args.iteration, args.area, args.state)
    try:
        result = wit_client.query_by_wiql(Wiql(query=wiql))
    except Exception as e:
        print(f"ERROR: WIQL query failed — {e}")
        sys.exit(1)

    ids = [ref.id for ref in (result.work_items or [])]
    if not ids:
        print("No work items found matching the given filters.")
        sys.exit(0)

    print(f"Fetching details for {len(ids)} work items...")
    try:
        raw_items = fetch_all(wit_client, ids)
    except Exception as e:
        print(f"ERROR: Failed to fetch work item details — {e}")
        sys.exit(1)

    normalized = [normalize(wi) for wi in raw_items]
    features, orphaned_stories, orphaned_tasks = build_hierarchy(normalized)

    total_features = len(features)
    total_stories = sum(len(f["stories"]) for f in features) + len(orphaned_stories)
    total_tasks = (
        sum(len(s["tasks"]) for f in features for s in f["stories"])
        + sum(len(s["tasks"]) for s in orphaned_stories)
        + len(orphaned_tasks)
    )

    output = {
        "metadata": {
            "org_url": org_url,
            "project": project,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "filters": {
                "iteration": args.iteration,
                "area": args.area,
                "state": args.state,
            },
            "totals": {
                "features": total_features,
                "stories": total_stories,
                "tasks": total_tasks,
            },
        },
        "features": features,
        "orphaned_stories": orphaned_stories,
        "orphaned_tasks": orphaned_tasks,
    }

    try:
        with open(args.output, "w", encoding="utf-8") as fh:
            json.dump(output, fh, indent=2, default=str)
    except Exception as e:
        print(f"ERROR: Could not write output file — {e}")
        sys.exit(1)

    print(f"Fetched {total_features} Features, {total_stories} User Stories, {total_tasks} Tasks")
    print(f"Output written to: {args.output}")


if __name__ == "__main__":
    main()
