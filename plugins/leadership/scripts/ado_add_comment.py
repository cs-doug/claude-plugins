#!/usr/bin/env python3
"""
ado_add_comment.py — Add a comment to an Azure DevOps work item.

Usage:
    python3 scripts/ado_add_comment.py --id 12345 --text "Your comment here"
    python3 scripts/ado_add_comment.py --id 12345 --file rationale.txt

Auth (env vars):
    AZURE_PERSONAL_ACCESS_TOKEN   PAT with Work Items read/write scope
"""

import argparse
import os
import sys

try:
    from azure.devops.connection import Connection
    from azure.devops.v7_1.work_item_tracking.models import CommentCreate
    from msrest.authentication import BasicAuthentication
except ImportError:
    print("ERROR: azure-devops package not installed.")
    print("Run: pip install azure-devops")
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="Add a comment to an Azure DevOps work item")
    parser.add_argument("--id", type=int, required=True, help="Work item ID")
    parser.add_argument("--project", help="ADO project name")
    parser.add_argument("--text", help="Comment text (plain text or HTML)")
    parser.add_argument("--file", help="Path to a text file whose contents become the comment")
    args = parser.parse_args()

    if not args.text and not args.file:
        print("ERROR: Provide comment via --text or --file")
        sys.exit(1)

    org_url = "https://dev.azure.com/CoreStack-Tech"    
    project = "Product_Mgmt"
    pat = os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN")

    if not pat:
        print("ERROR: AZURE_PERSONAL_ACCESS_TOKEN environment variable not set")
        sys.exit(1)

    if args.file:
        try:
            with open(args.file, encoding="utf-8") as fh:
                comment_text = fh.read()
        except Exception as e:
            print(f"ERROR: Could not read file '{args.file}' — {e}")
            sys.exit(1)
    else:
        comment_text = args.text

    credentials = BasicAuthentication("", pat)
    connection = Connection(base_url=org_url, creds=credentials)
    wit_client = connection.clients.get_work_item_tracking_client()

    try:
        result = wit_client.add_comment(
            CommentCreate(text=comment_text),
            project,
            args.id,
        )
    except Exception as e:
        print(f"ERROR: Failed to add comment to work item {args.id} — {e}")
        sys.exit(1)

    print(f"Comment added to work item #{args.id} (comment ID: {result.id})")
    print(f"View: {org_url}/{project}/_workitems/edit/{args.id}")


if __name__ == "__main__":
    main()
