#!/usr/bin/env python3
"""
dbt-snowflake-ops | Module 1: PR Summary Comment Reporter
===============================================================================
Fetches execution artifacts (`run_results.json`) from a native Snowflake
DBT PROJECT run using `DBT_PROJECT_EXECUTION_HISTORY` and
`SYSTEM$LOCATE_DBT_ARTIFACTS`, parses model/test outcomes & timings, and posts
(or updates) a sticky Markdown summary comment on the GitHub Pull Request.

Falls back to `SYSTEM$GET_DBT_LOG` when `run_results.json` was not emitted
(e.g., compilation/YAML parse errors).

Zero external dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

COMMENT_MARKER = "<!-- dbt-snowflake-ops-ci-comment -->"
MAX_ERROR_MSG_LEN = 220
MAX_LOG_SNIPPET_CHARS = 3500


# -----------------------------------------------------------------------------
# Snowflake CLI Helpers
# -----------------------------------------------------------------------------
def run_snow_sql(query: str) -> list[dict[str, Any]]:
    """Execute a SQL statement via Snowflake CLI (`snow sql -x --format json`)."""
    cmd = ["snow", "sql", "-x", "--format", "json", "-q", query]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"snow sql failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    raw = proc.stdout.strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    # `snow sql --format json` returns either a list of row dicts or nested lists for multi-statement output
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], list):
        return parsed[-1]
    return parsed if isinstance(parsed, list) else []


def get_row_value(row: dict[str, Any], key: str) -> Any:
    """Case-insensitive dictionary lookup for Snowflake JSON row outputs."""
    for k, v in row.items():
        if k.lower() == key.lower():
            return v
    return None


def fetch_latest_execution(database: str, schema: str, project: str) -> dict[str, Any] | None:
    """Query DBT_PROJECT_EXECUTION_HISTORY for the most recent execution of the PR project."""
    sql = f"""
    SELECT
        QUERY_ID,
        OBJECT_NAME,
        COMMAND,
        QUERY_START_TIME,
        QUERY_END_TIME,
        EXECUTION_STATUS
    FROM TABLE(SNOWFLAKE.INFORMATION_SCHEMA.DBT_PROJECT_EXECUTION_HISTORY(
        DATABASE => '{database}',
        SCHEMA => '{schema}',
        OBJECT_NAME => '{project}'
    ))
    ORDER BY QUERY_START_TIME DESC
    LIMIT 1;
    """
    rows = run_snow_sql(sql)
    return rows[0] if rows else None


def locate_dbt_artifacts(query_id: str) -> str | None:
    """Resolve the internal stage path (snow://dbt/...) for a run's artifacts."""
    rows = run_snow_sql(f"SELECT SYSTEM$LOCATE_DBT_ARTIFACTS('{query_id}') AS artifact_path;")
    if not rows:
        return None
    return get_row_value(rows[0], "artifact_path")


def fetch_dbt_log(query_id: str) -> str | None:
    """Fetch execution console logs via SYSTEM$GET_DBT_LOG for fallback diagnostics."""
    try:
        rows = run_snow_sql(f"SELECT SYSTEM$GET_DBT_LOG('{query_id}') AS dbt_log;")
        if rows:
            val = get_row_value(rows[0], "dbt_log")
            return str(val) if val else None
    except Exception as exc:  # pragma: no cover - best-effort fallback
        print(f"::warning::Failed to fetch SYSTEM$GET_DBT_LOG: {exc}", file=sys.stderr)
    return None


def extract_run_results_from_dir(search_dir: Path) -> dict[str, Any] | None:
    """Locate and load `run_results.json` directly or inside a downloaded `.zip` archive."""
    for direct in search_dir.rglob("run_results.json"):
        return json.loads(direct.read_text(encoding="utf-8"))

    for archive in search_dir.rglob("*.zip"):
        try:
            with zipfile.ZipFile(archive, "r") as zf:
                for member in zf.namelist():
                    if member.endswith("run_results.json"):
                        with zf.open(member) as fh:
                            return json.loads(fh.read().decode("utf-8"))
        except zipfile.BadZipFile:
            continue
    return None


def download_run_results(artifact_path: str) -> dict[str, Any] | None:
    """Download artifacts from `snow://dbt/...` into a temp dir and parse `run_results.json`."""
    normalized = artifact_path.rstrip("/")
    stage_ref = normalized if normalized.startswith("@") else f"@{normalized}"

    with tempfile.TemporaryDirectory(prefix="dbt_ops_artifacts_") as tmp:
        tmp_path = Path(tmp)
        # Try snow stage copy first (handles snow:// URIs cleanly in Snowflake CLI 3.x)
        attempts = [
            ["snow", "stage", "copy", f"{stage_ref}/", str(tmp_path), "--recursive", "-x"],
            ["snow", "sql", "-x", "-q", f"GET '{artifact_path}' 'file://{tmp_path}/';"],
        ]
        for cmd in attempts:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                parsed = extract_run_results_from_dir(tmp_path)
                if parsed is not None:
                    return parsed
    return None


# -----------------------------------------------------------------------------
# Parsing & Markdown Rendering
# -----------------------------------------------------------------------------
def classify_status(raw_status: str) -> str:
    """Normalize dbt result statuses into pass / warn / fail / skip."""
    s = (raw_status or "").lower()
    if s in {"success", "pass"}:
        return "pass"
    if s in {"warn"}:
        return "warn"
    if s in {"error", "fail", "runtime error"}:
        return "fail"
    return "skip"


def infer_resource_type(unique_id: str) -> str:
    """Extract dbt resource type prefix from unique_id (e.g., model.pkg.name -> model)."""
    if "." in unique_id:
        return unique_id.split(".", 1)[0]
    return "other"


def short_node_name(unique_id: str) -> str:
    """Convert `model.my_pkg.fct_orders` into `fct_orders`."""
    parts = unique_id.split(".")
    return parts[-1] if parts else unique_id


def truncate_text(text: str | None, limit: int = MAX_ERROR_MSG_LEN) -> str:
    if not text:
        return ""
    cleaned = " ".join(str(text).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def summarize_run_results(run_results: dict[str, Any]) -> dict[str, Any]:
    """Compute structured counts, failures, warnings, and slowest nodes."""
    results = run_results.get("results", []) or []
    counts_by_type: dict[str, dict[str, int]] = defaultdict(
        lambda: {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    )
    totals = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    timings: list[dict[str, Any]] = []

    for item in results:
        unique_id = str(item.get("unique_id", "unknown"))
        rtype = infer_resource_type(unique_id)
        raw_status = str(item.get("status", "unknown"))
        bucket = classify_status(raw_status)
        exec_time = float(item.get("execution_time") or 0.0)
        message = item.get("message") or ""
        failure_count = item.get("failures")

        counts_by_type[rtype][bucket] += 1
        totals[bucket] += 1

        entry = {
            "unique_id": unique_id,
            "name": short_node_name(unique_id),
            "resource_type": rtype,
            "status": raw_status,
            "execution_time": exec_time,
            "message": message,
            "failures": failure_count,
        }

        if bucket == "fail":
            failures.append(entry)
        elif bucket == "warn":
            warnings.append(entry)

        if bucket != "skip":
            timings.append(entry)

    timings.sort(key=lambda x: x["execution_time"], reverse=True)

    return {
        "elapsed_time": float(run_results.get("elapsed_time") or 0.0),
        "dbt_version": (run_results.get("metadata") or {}).get("dbt_version", "unknown"),
        "invocation_id": (run_results.get("metadata") or {}).get("invocation_id", "n/a"),
        "counts_by_type": dict(counts_by_type),
        "totals": totals,
        "failures": failures,
        "warnings": warnings,
        "slowest": timings[:10],
        "total_nodes": len(results),
    }


def render_pr_comment(
    *,
    project_fqn: str,
    run_outcome: str,
    slim_ci: bool,
    clone_target: str,
    query_id: str | None,
    run_results: dict[str, Any] | None,
    dbt_log: str | None,
    workflow_run_url: str | None = None,
) -> str:
    """Render an idempotent, dbt Cloud-style Markdown summary comment for GitHub PRs."""
    summary = summarize_run_results(run_results) if run_results else None

    if run_outcome == "success" and (not summary or summary["totals"]["fail"] == 0):
        if summary and summary["totals"]["warn"] > 0:
            header_icon, header_label = "⚠️", "dbt Slim CI Passed with Warnings"
        else:
            header_icon, header_label = "✅", "dbt Slim CI Passed"
    else:
        header_icon, header_label = "❌", "dbt Slim CI Failed"

    mode_label = "Slim CI (`state:modified+` + `--defer`)" if slim_ci else "Full Build (no prior prod state)"
    lines: list[str] = [
        COMMENT_MARKER,
        f"## {header_icon} {header_label}",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Snowflake Project** | `{project_fqn}` |",
        f"| **Isolated Target** | `{clone_target}` |",
        f"| **Execution Mode** | {mode_label} |",
        f"| **Snowflake Query ID** | `{query_id or 'unavailable'}` |",
    ]

    if summary:
        lines.append(f"| **Elapsed Time** | `{summary['elapsed_time']:.1f}s` (dbt `{summary['dbt_version']}`) |")
        lines.append(f"| **Invocation ID** | `{summary['invocation_id']}` |")
    if workflow_run_url:
        lines.append(f"| **Workflow Run** | [View GitHub Actions logs]({workflow_run_url}) |")

    lines.append("")

    if summary and summary["total_nodes"] > 0:
        lines.extend(
            [
                "### Execution Summary",
                "",
                "| Resource Type | ✅ Pass | ⚠️ Warn | ❌ Fail | ⏭️ Skip |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
        for rtype in sorted(summary["counts_by_type"].keys()):
            c = summary["counts_by_type"][rtype]
            lines.append(
                f"| `{rtype}` | {c['pass']} | {c['warn']} | {c['fail']} | {c['skip']} |"
            )
        t = summary["totals"]
        lines.append(
            f"| **Total ({summary['total_nodes']})** | **{t['pass']}** | **{t['warn']}** | **{t['fail']}** | **{t['skip']}** |"
        )
        lines.append("")

        if summary["failures"]:
            lines.extend(
                [
                    "### ❌ Failures & Errors",
                    "",
                    "| Node | Type | Status | Details |",
                    "| :--- | :--- | :---: | :--- |",
                ]
            )
            for item in summary["failures"][:25]:
                detail = truncate_text(item["message"])
                if item["failures"] is not None and item["resource_type"] == "test":
                    detail = f"Failed rows: `{item['failures']}` — {detail}" if detail else f"Failed rows: `{item['failures']}`"
                lines.append(
                    f"| `{escape_md_cell(item['name'])}` | `{item['resource_type']}` | `{item['status']}` | {escape_md_cell(detail)} |"
                )
            if len(summary["failures"]) > 25:
                lines.append(f"\n_…and {len(summary['failures']) - 25} more failures._")
            lines.append("")

        if summary["warnings"]:
            lines.extend(
                [
                    "<details>",
                    f"<summary>⚠️ Warnings ({len(summary['warnings'])})</summary>",
                    "",
                    "| Node | Type | Details |",
                    "| :--- | :--- | :--- |",
                ]
            )
            for item in summary["warnings"][:25]:
                lines.append(
                    f"| `{escape_md_cell(item['name'])}` | `{item['resource_type']}` | {escape_md_cell(truncate_text(item['message']))} |"
                )
            lines.extend(["", "</details>", ""])

        if summary["slowest"]:
            lines.extend(
                [
                    "<details>",
                    f"<summary>⏱️ Top {len(summary['slowest'])} Slowest Nodes</summary>",
                    "",
                    "| Node | Type | Status | Duration |",
                    "| :--- | :--- | :---: | :---: |",
                ]
            )
            for item in summary["slowest"]:
                lines.append(
                    f"| `{escape_md_cell(item['name'])}` | `{item['resource_type']}` | `{item['status']}` | `{item['execution_time']:.2f}s` |"
                )
            lines.extend(["", "</details>", ""])
    elif summary and summary["total_nodes"] == 0:
        lines.extend(
            [
                "> ℹ️ **No modified models or tests matched the Slim CI selector.** Nothing needed to be rebuilt.",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "> ⚠️ **`run_results.json` was not produced** (typically caused by a dbt compilation, Jinja, or YAML error before execution).",
                "",
            ]
        )

    if dbt_log and (run_outcome != "success" or summary is None):
        snippet = dbt_log[-MAX_LOG_SNIPPET_CHARS:]
        lines.extend(
            [
                "<details>",
                "<summary>📜 Snowflake dbt Execution Log Tail (<code>SYSTEM$GET_DBT_LOG</code>)</summary>",
                "",
                "```text",
                snippet,
                "```",
                "",
                "</details>",
                "",
            ]
        )

    lines.append("_Generated by [dbt-snowflake-ops](https://github.com/dbt-snowflake-ops) Module 1._")
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# GitHub PR Comment API (Sticky Update)
# -----------------------------------------------------------------------------
def github_api_request(url: str, token: str, method: str = "GET", payload: dict[str, Any] | None = None) -> Any:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "dbt-snowflake-ops-ci-reporter",
    }
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API {method} {url} failed ({exc.code}): {err_body}") from exc


def upsert_pr_comment(repo: str, pr_number: int, body: str, token: str) -> str:
    """Find an existing comment with COMMENT_MARKER and update it, or create a new one."""
    base_url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments?per_page=100"
    comments = github_api_request(base_url, token, method="GET")

    existing_id = None
    for comment in comments:
        if COMMENT_MARKER in (comment.get("body") or ""):
            existing_id = comment.get("id")
            break

    if existing_id:
        patch_url = f"https://api.github.com/repos/{repo}/issues/comments/{existing_id}"
        res = github_api_request(patch_url, token, method="PATCH", payload={"body": body})
        return str(res.get("html_url", patch_url))

    post_url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    res = github_api_request(post_url, token, method="POST", payload={"body": body})
    return str(res.get("html_url", post_url))


# -----------------------------------------------------------------------------
# CLI Entrypoint
# -----------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch Snowflake dbt run_results.json and post a sticky PR summary comment."
    )
    parser.add_argument("--database", required=True, help="Snowflake database hosting the PR DBT PROJECT")
    parser.add_argument("--schema", required=True, help="Snowflake schema hosting the PR DBT PROJECT")
    parser.add_argument("--project", required=True, help="PR DBT PROJECT object name")
    parser.add_argument("--pr-number", type=int, required=True, help="GitHub Pull Request number")
    parser.add_argument("--repo", required=True, help="GitHub repository (owner/repo)")
    parser.add_argument("--run-outcome", default="success", help="Step outcome from dbt execution")
    parser.add_argument("--slim-ci", default="true", help="'true' if Slim CI deferral was active")
    parser.add_argument("--clone-target", default="n/a", help="Isolated PR database/schema target")
    parser.add_argument("--run-results-file", help="Optional local run_results.json path (for testing/dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Print rendered Markdown instead of calling GitHub API")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    project_fqn = f"{args.database}.{args.schema}.{args.project}"
    slim_ci = str(args.slim_ci).lower() == "true"

    query_id: str | None = None
    run_results: dict[str, Any] | None = None
    dbt_log: str | None = None

    if args.run_results_file:
        run_results = json.loads(Path(args.run_results_file).read_text(encoding="utf-8"))
        query_id = "local-dry-run"
    else:
        try:
            latest = fetch_latest_execution(args.database, args.schema, args.project)
            if latest:
                query_id = get_row_value(latest, "query_id")
            if query_id:
                artifact_path = locate_dbt_artifacts(query_id)
                if artifact_path:
                    run_results = download_run_results(artifact_path)
                if run_results is None or args.run_outcome != "success":
                    dbt_log = fetch_dbt_log(query_id)
        except Exception as exc:
            print(f"::warning::Could not fetch Snowflake dbt artifacts: {exc}", file=sys.stderr)

    server_url = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_id = os.environ.get("GITHUB_RUN_ID")
    workflow_run_url = f"{server_url}/{args.repo}/actions/runs/{run_id}" if run_id else None

    comment_body = render_pr_comment(
        project_fqn=project_fqn,
        run_outcome=args.run_outcome,
        slim_ci=slim_ci,
        clone_target=args.clone_target,
        query_id=query_id,
        run_results=run_results,
        dbt_log=dbt_log,
        workflow_run_url=workflow_run_url,
    )

    if args.dry_run:
        print(comment_body)
        return 0

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("::error::GITHUB_TOKEN environment variable is required to post PR comments.", file=sys.stderr)
        return 1

    url = upsert_pr_comment(args.repo, args.pr_number, comment_body, token)
    print(f"Posted/updated dbt Slim CI PR comment: {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
