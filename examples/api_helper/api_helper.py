# Copyright (C) 2022 - 2026 Synopsys, Inc. and ANSYS, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Command-line helper for querying HPS projects and RMS scalers through the REST API.

Subcommands:

``projects``
    List projects with their permissions, tasks, and output files. Optionally monitor them,
    and remove stale or broken projects.

``rms``
    Check RMS scalers and compute resource sets (CRS sets) for problems. Use ``--show-healthy``
    to list healthy sets too.

Examples::

    python api_helper.py projects --access-token $TOKEN --filter nozzle --verbose
    python api_helper.py projects --monitor --remove quick old broken
    python api_helper.py projects --max-projects 0
    python api_helper.py rms --url https://hps.example.com/hps --headers accountId:12345678
    python api_helper.py rms --show-healthy --verbose
"""

import argparse
import logging
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

from marshmallow.utils import missing

from ansys.hps.client import HPSError
from ansys.hps.client.examples import base_parser, client_from_args
from ansys.hps.client.jms import File, JmsApi, Project, ProjectApi
from ansys.hps.client.rms import ClusterInfo, ComputeResourceSet, RmsApi

log = logging.getLogger(__name__)

PAGE_SIZE = 100
FETCH_PAGE_SIZE = 20
MONITOR_INTERVAL_S = 10
REMOVE_CHOICES = ["quick", "old", "broken"]
STATUS_KEYS = ["evaluated", "pending", "failed", "running", "timeout"]


def _get(value, default=None):
    """Return ``value``, or ``default`` if it is unset (``None`` or marshmallow ``missing``)."""
    return default if value is None or value is missing else value


def _matches_filter(filter_text: str | None, *values: str | None) -> bool:
    if filter_text is None:
        return True
    needle = filter_text.lower()
    return any(needle in (value or "").lower() for value in values)


def _hours_minutes(seconds: float) -> str:
    return f"{int(seconds // 3600)}h {int(seconds % 3600 // 60)}m"


def _get_all(list_fn, count_fn) -> list:
    """Fetch every object by paging, since list endpoints return only one page by default."""
    total = count_fn()
    items = []
    while len(items) < total:
        page = list_fn(limit=PAGE_SIZE, offset=len(items))
        if not page:
            break
        items.extend(page)
    return items


def _fetch_all(list_fn, what: str, max_items: int | None = None) -> list:
    """Fetch objects page by page, stopping at ``max_items`` if given.

    Logs once more than a first page of items is received, so short lists print nothing extra.
    """
    items: list = []
    seen: set[str] = set()
    announced = False
    while max_items is None or len(items) < max_items:
        offset = len(items)
        limit = FETCH_PAGE_SIZE
        if max_items is not None:
            limit = min(limit, max_items - offset)
        page = list_fn(limit=limit, offset=offset)
        if not page:
            break
        new = [item for item in page if item.id not in seen]
        if max_items is not None:
            new = new[: max_items - offset]
        if not new:
            log.warning(f"Server returned only {what} already fetched; stopping")
            break
        seen.update(item.id for item in new)
        items.extend(new)
        if len(items) > FETCH_PAGE_SIZE and not announced:
            log.info(f"Over {FETCH_PAGE_SIZE} {what}; fetching the rest in pages")
            announced = True
    return items


def check_project_stats(
    project: Project, greater_than_zero: list[str], equal_zero: list[str], empty_value: bool = True
) -> bool:
    """Return whether the project's eval_status counts meet the given conditions.

    Projects without any eval_status yet return ``empty_value``.
    """
    statuses = project.statistics["eval_status"]
    if "pending" not in statuses:
        return empty_value
    if any(statuses.get(item, 0) <= 0 for item in greater_than_zero):
        return False
    if any(statuses.get(item, 0) > 0 for item in equal_zero):
        return False
    return True


def _removal_reason(project: Project, age_hours: int, remove: list[str]) -> str | None:
    if "quick" in remove and age_hours >= 1:
        return "quick: older than 1 hour"
    if "old" in remove and age_hours > 48:
        return "old: older than 2 days"
    if "broken" in remove and check_project_stats(
        project, [], ["running", "evaluated", "failed"], False
    ):
        if check_project_stats(project, [], ["pending"]):
            if age_hours > 1:
                return "broken: no tasks in any valid state"
        elif age_hours > 6:
            return "broken: pending for over 6 hours"
    return None


def _show_files(proj_api: ProjectApi, file_ids: list[str]) -> None:
    if not file_ids:
        return
    files: list[File] = []
    for start in range(0, len(file_ids), FETCH_PAGE_SIZE):
        response = proj_api.client.session.post(
            proj_api.url + "/files:query", json={"id": file_ids[start : start + FETCH_PAGE_SIZE]}
        )
        files.extend(File.Meta.schema(many=True).load(response.json()["files"]))
    for name, count in Counter(f.name for f in files).items():
        group = [f for f in files if f.name == name]
        if count > 3:
            log.info(f"{' ' * 12}{name}:{group[0].format} -> {count} times")
        for start in range(0, len(group), 4):
            line = f"{' ' * 12}---"
            for f in group[start : start + 4]:
                path = (f.evaluation_path or "")[:30].rjust(30)
                file_type = (f.type or "").split("/")[0][:6].ljust(6)
                line += f" {path} -{f.size}b-{file_type} "
            log.info(line)


def _task_queue(resources) -> str:
    hpc = _get(resources.hpc_resources)
    return _get(hpc.queue, "NotSet") if hpc is not None else "NotSet"


def _show_task(proj_api: ProjectApi, task) -> None:
    tds = task.task_definition_snapshot
    resources = _get(tds.resource_requirements)
    num_cores = _get(resources.num_cores) if resources is not None else None
    cores = f"{num_cores:g} cores" if num_cores is not None else "cores not set"
    software = ", ".join(str(_get(s.name, "?")) for s in _get(tds.software_requirements, []))
    log.info(f"{' ' * 8}{tds.name}:{task.job_id}->{task.eval_status}  {software} {cores}")
    if task.eval_status == "running":
        log.info(f"{' ' * 10}Running on evaluator: {task.host_id}")
    elif task.eval_status in ["evaluated", "failed"]:
        log.info(f"{' ' * 10}{task.eval_status} on evaluator: {task.host_id}")
    if resources is not None:
        log.info(
            f"{' ' * 10}Task Def: {task.task_definition_id}"
            f" CRS: {resources.compute_resource_set_id} -> {_task_queue(resources)}"
        )
    log.info(f"{' ' * 10}Files:")
    _show_files(proj_api, _get(task.output_file_ids, []))


def _show_project(client, jms_api: JmsApi, project: Project, args) -> None:
    now = datetime.now(timezone.utc)
    created_age = (now - project.creation_time).total_seconds()
    modified_age = (now - project.modification_time).total_seconds()
    age_hours = int(created_age / 3600)

    log.info("")
    log.info(
        f"    Project: LastModified: ({_hours_minutes(modified_age)} old)"
        f" Created: ({_hours_minutes(created_age)} old)  {project.name}: {project.id}"
    )

    reason = _removal_reason(project, age_hours, args.remove or [])
    if reason:
        log.info(f"    === Removing project ({reason}): age {age_hours}h.")
        jms_api.delete_project(project)
        return

    proj_api = ProjectApi(client, project.id)
    permissions = proj_api.get_permissions()
    permission_labels = []
    for permission in permissions:
        if permission.permission_type == "anyone":
            subject = "anyone"
        else:
            subject = _get(permission.value_name) or _get(permission.value_id) or "unknown"
            subject = f"{permission.permission_type} {subject}"
        permission_labels.append(f"{subject}: {permission.role}")
    log.info(f"    Permissions: {', '.join(permission_labels) or 'None'}")

    tasks = _fetch_all(lambda **page: proj_api.get_tasks(sort="id", **page), "tasks")
    if not tasks:
        log.info("    === No Tasks")
        return

    statuses = project.statistics["eval_status"]
    summary = {key: statuses[key] for key in STATUS_KEYS if key in statuses}
    log.info(f"    === Tasks {summary}")
    if args.verbose:
        for task in tasks:
            _show_task(proj_api, task)


def show_projects(client, args) -> None:
    jms_api = JmsApi(client)
    # Newest-modified first, matching the display order. If projects change while paging,
    # offsets can shift; _fetch_all drops the resulting duplicates.
    max_projects = args.max_projects or None
    projects: list[Project] = _fetch_all(
        lambda **page: jms_api.get_projects(statistics=True, sort="-modification_time", **page),
        "projects",
        max_projects,
    )
    if (
        max_projects is not None
        and max_projects > FETCH_PAGE_SIZE
        and len(projects) == max_projects
    ):
        log.info(
            f"Fetched up to {max_projects} most recently modified projects"
            " (use --max-projects 0 for all)"
        )

    if args.filter:
        log.info(f"Filtering projects by name or ID containing '{args.filter}'")
        projects = [p for p in projects if _matches_filter(args.filter, p.name, p.id)]
    if args.limited_monitor:
        log.info("Limited monitoring: showing only projects with pending, running or failed tasks")
        projects = [
            p for p in projects if not check_project_stats(p, [], ["failed", "running", "pending"])
        ]

    log.info(f"=== Projects ({len(projects)})")
    now = datetime.now(timezone.utc)
    for index, project in enumerate(projects, start=1):
        modified_age = (now - project.modification_time).total_seconds()
        # Without --remove, only the 4 most recent projects and those modified in the last 3 days.
        if not args.remove and index > 4 and modified_age > 72 * 3600:
            continue
        try:
            _show_project(client, jms_api, project, args)
        except HPSError as e:
            log.error(f"    {project.name}: {e}")


def _monitor(run_once) -> None:
    errors: Counter[str] = Counter()
    while True:
        try:
            run_once()
        except Exception as e:  # Keep monitoring through transient server errors.
            message = str(e)[:150]
            errors[message] += 1
            log.error(f"{message} (seen {errors[message]} times)")
        time.sleep(MONITOR_INTERVAL_S)


@dataclass
class _CrsCheck:
    crs: ComputeResourceSet
    info: ClusterInfo | None
    problems: list[str] = field(default_factory=list)


def _check_crs(rms_api: RmsApi, crs: ComputeResourceSet) -> _CrsCheck:
    try:
        info = rms_api.get_cluster_info(crs.id)
    except HPSError as e:
        return _CrsCheck(crs, None, [f"cluster info not available ({e})"])

    queues = _get(info.queues, [])
    problems = []
    if not queues:
        problems.append("no queues configured")
    for queue in queues:
        props = _get(queue.additional_props, {})
        absent = [key for key in ("max_nodes", "supported_products") if key not in props]
        if absent:
            problems.append(f"queue '{queue.name}' missing {', '.join(absent)}")
    return _CrsCheck(crs, info, problems)


def _queue_cores(info: ClusterInfo, queue) -> tuple[int, int]:
    node_names = {
        name for group in _get(queue.node_groups, []) for name in _get(group.node_names, [])
    }
    reserved = total = 0
    for node in _get(info.nodes, []):
        if node.name in node_names:
            total += _get(node.total_cores, 0)
            reserved += _get(node.reserved_cores, 0)
    return reserved, total


def _log_scaler(scaler) -> None:
    version = _get(scaler.build_info, {}).get("version")
    log.info(f"    Scaler {scaler.id}: {scaler.host_id} {scaler.host_name} version={version}")


def _log_check(check: _CrsCheck, verbose: bool) -> None:
    log.info(f"        {check.crs.name}: {check.crs.id}")
    if check.info is not None:
        for queue in _get(check.info.queues, []):
            reserved, total = _queue_cores(check.info, queue)
            log.info(f"            {queue.name} -> {reserved}/{total} cores reserved")
            if verbose:
                for prop, value in _get(queue.additional_props, {}).items():
                    log.info(f"                {prop}: {value}")
    for problem in check.problems:
        log.info(f"            Problem: {problem}")


def _log_crs_sets(title: str, entries: list, verbose: bool) -> None:
    log.info(f"=== {title}")
    if not entries:
        log.info("    None")
    for scaler, broken in entries:
        _log_scaler(scaler)
        for check in broken:
            _log_check(check, verbose)


def check_rms(client, args) -> None:
    rms_api = RmsApi(client)
    scalers = _get_all(rms_api.get_scalers, rms_api.get_scalers_count)
    crs_sets = _get_all(rms_api.get_compute_resource_sets, rms_api.get_compute_resource_sets_count)
    if args.filter:
        log.info(f"Filtering CRS sets by name or ID containing '{args.filter}'")
        crs_sets = [c for c in crs_sets if _matches_filter(args.filter, c.name, c.id)]
    log.info(f"=== Checking {len(crs_sets)} CRS sets on {len(scalers)} scalers")

    scaler_ids = {scaler.id for scaler in scalers}
    checks: dict[str, list[_CrsCheck]] = defaultdict(list)
    unmatched: list[ComputeResourceSet] = []
    for crs in crs_sets:
        if crs.scaler_id in scaler_ids:
            checks[crs.scaler_id].append(_check_crs(rms_api, crs))
        else:
            unmatched.append(crs)

    failed, duplicate, healthy = [], [], []
    for scaler in scalers:
        scaler_checks = checks.get(scaler.id, [])
        broken = [c for c in scaler_checks if c.problems]
        working = [c for c in scaler_checks if not c.problems]
        if working:
            healthy.append((scaler, working))
        if not broken:
            continue
        if len(broken) == len(scaler_checks):
            failed.append((scaler, broken))
        else:
            duplicate.append((scaler, broken))

    if args.show_healthy:
        _log_crs_sets("Healthy CRS sets", healthy, args.verbose)
    _log_crs_sets("Failed RMS sets", failed, args.verbose)
    _log_crs_sets("Duplicate RMS sets (scaler also has working CRS sets)", duplicate, args.verbose)

    log.info("=== Unmatched CRS sets (scaler not found)")
    if not unmatched:
        log.info("    None")
    for crs in unmatched:
        log.info(f"    {crs.name}: {crs.id} scaler_id={crs.scaler_id}")


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return number


def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    projects = subparsers.add_parser(
        "projects", parents=[base_parser], help="List, monitor or remove projects."
    )
    projects.add_argument("-f", "--filter", default=None, help="Match projects by name or ID.")
    projects.add_argument(
        "-n",
        "--max-projects",
        type=_non_negative_int,
        default=100,
        help="Check only the N most recently modified projects (default 100; 0 for all).",
    )
    projects.add_argument("-v", "--verbose", action="store_true", help="Show tasks and files.")
    projects.add_argument("-m", "--monitor", action="store_true", help="Refresh until stopped.")
    projects.add_argument(
        "-l",
        "--limited-monitor",
        action="store_true",
        help="Monitor only projects with pending, running or failed tasks.",
    )
    projects.add_argument(
        "-r",
        "--remove",
        nargs="+",
        choices=REMOVE_CHOICES,
        help="Remove projects: quick (older than 1 hour), old (older than 2 days), "
        "broken (no tasks in a valid state, or pending for too long).",
    )

    rms = subparsers.add_parser(
        "rms", parents=[base_parser], help="Check scalers and compute resource sets."
    )
    rms.add_argument("-f", "--filter", default=None, help="Match CRS sets by name or ID.")
    rms.add_argument("-v", "--verbose", action="store_true", help="Show queue properties.")
    rms.add_argument(
        "--show-healthy",
        action="store_true",
        help="Show healthy CRS sets and their scaler queues.",
    )

    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = _parse_args(argv)
    logging.basicConfig(format="[%(asctime)s | %(levelname)s] %(message)s", level=logging.INFO)

    try:
        client = client_from_args(args)
        log.info(f"HPS URL: {client.url}")
        if args.command == "rms":
            check_rms(client, args)
        elif args.monitor or args.limited_monitor:
            _monitor(lambda: show_projects(client, args))
        else:
            show_projects(client, args)
    except HPSError as e:
        log.error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
