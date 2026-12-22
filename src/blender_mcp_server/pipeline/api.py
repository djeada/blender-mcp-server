"""Everything a client can do with an asset project, independent of how the request arrived.

The MCP tools and the Blender panel's service both come through here, so there is one set of checks and one record.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.headless import PIPELINE_STEP
from blender_mcp_server.pipeline import (
    compiler,
    engines,
    explore,
    library,
    representations,
    resources,
    reviews,
    revisions,
    search,
    storage,
    style,
)
from blender_mcp_server.pipeline.runner import MANAGER, MAX_BATCH, reproducibility
from blender_mcp_server.pipeline.store import KINDS, Registry, conflict, file_digest
from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from blender_mcp_server.headless import HeadlessBlenderExecutor
    from blender_mcp_server.shared import policy

    Authorize = Callable[[str], str]

REGIONS_FORMAT = "blender-mcp-regions/1"
# Actions that only read; the rest need pipeline.write, or pipeline.run when they start Blender or an engine.
READ = frozenset({"history", "diff", "usage", "representations", "regions", "review", "variants", "evidence"})
RUN = frozenset(
    {"measure", "style", "review_start", "review_correct", "review_check", "explore", "variant_sheet", "engine_check"}
)
ACTIONS = (
    "representations",
    "represent",
    "snapshot",
    "history",
    "diff",
    "branch",
    "restore",
    "regions",
    "measure",
    "style",
    "review_start",
    "review",
    "review_update",
    "review_correct",
    "review_check",
    "explore",
    "variants",
    "variant_sheet",
    "judge",
    "promote",
    "engine_check",
    "evidence",
    "usage",
    "prune",
)


@dataclass
class Host:
    """What the caller provides: its policy, a way to start Blender and the groups it may use."""

    policy: policy.Policy
    executor: Callable[[str], Awaitable[HeadlessBlenderExecutor]]
    require_groups: Callable[[dict], None]


def open_project(host: Host, project: str, command: str, *, create: str | None = None) -> tuple[Registry, Authorize]:
    """Check permission and the project path, then open its registry."""
    host.policy.require_command(command)
    if not Path(project).is_absolute():
        raise protocol.InvalidArgumentsError("'project' must be the absolute path of the project directory")
    authorize = resources.authorizer(host.policy)
    root = authorize(project)
    registry = Registry.create(root, create or None) if create is not None else Registry(root)
    return registry, authorize


def require(value: Any, name: str, action: str) -> Any:
    if value is None:
        raise protocol.InvalidArgumentsError(f"Action '{action}' needs '{name}'")
    return value


# -- definitions -------------------------------------------------------------------------


def define(
    registry: Registry,
    authorize: Authorize,
    action: str,
    kind: str | None,
    entity_id: str | None,
    data: dict[str, Any] | None,
    tags: list[str] | None,
    version: int | None,
    query: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    """The library actions that read or change one kind of definition."""
    if kind not in KINDS:
        raise protocol.InvalidArgumentsError(f"Action '{action}' needs 'kind': {', '.join(KINDS)}")
    if action == "list":
        return registry.search(kind, query=query, tag=tags[0] if tags else None, limit=limit, offset=offset)
    name = require(entity_id, "id", action)
    if action == "get":
        return registry.get(kind, name, version)
    if action == "create":
        return library.create(registry, kind, name, require(data, "data", action), tags, authorize)
    if action == "update":
        return library.update(registry, kind, name, data, tags, version, authorize)
    if action == "fork":
        return library.fork(registry, kind, name, data, version)
    if action == "delete":
        return library.delete(registry, kind, name)
    return registry.archive(kind, name, archived=action == "archive")


async def contact_sheet(host: Host, registry: Registry, cells: list[dict], label: str = "sheet") -> dict[str, Any]:
    if not cells:
        raise protocol.InvalidArgumentsError("Nothing there has an image or a material to show")
    executor = await host.executor("pipeline.run")
    output = registry.path(f"reviews/{label}-{time.strftime('%Y%m%d-%H%M%S')}.png")
    number = 1
    while output.exists():
        number += 1
        output = output.with_name(f"{label}-{time.strftime('%Y%m%d-%H%M%S')}-{number}.png")
    output.parent.mkdir(exist_ok=True)
    outcome = await executor.execute_command(
        PIPELINE_STEP,
        {"operations": [{"contact_sheet": {"cells": cells, "output": str(output)}}], "start_empty": True},
        factory_startup=True,
    )
    sheet: dict[str, Any] = outcome["results"][0]
    if len(cells) > len(sheet["legend"]):
        sheet["omitted"] = len(cells) - len(sheet["legend"])
    return sheet


# -- builds ------------------------------------------------------------------------------


def plan_summary(plan: dict) -> dict[str, Any]:
    return {
        "plan_hash": plan["hash"],
        "template": plan["template"],
        "profile": plan["profile"],
        "parameters": plan["parameters"],
        "resources": {slot: f"{item['id']}@{item['version']}" for slot, item in plan["resources"].items()},
        "overrides": plan["overrides"],
        "steps": [
            {
                "id": step["id"],
                "type": step["type"],
                **{key: step[key] for key in ("recipe", "command", "slot", "file", "prompt") if key in step},
                **({"generator": f"{g['id']}@{g['version']}"} if (g := step.get("generator")) else {}),
            }
            for step in plan["steps"]
        ],
        "outputs": {name: item["file"] for name, item in plan["outputs"].items()},
        "reproducibility": reproducibility(plan),
    }


async def dry_run(host: Host, registry: Registry, asset: str) -> dict[str, Any]:
    plan, version = compiler.compile_asset(registry, asset)
    summary = {"asset": asset, "asset_version": version, **plan_summary(plan)}
    try:
        MANAGER.authorize_plan(registry, plan, await host.executor("pipeline.run"))
        summary["allowed"] = True
    except (PermissionError, protocol.BridgeError) as exc:
        summary.update(allowed=False, reason=str(exc))
    return summary


def start(
    host: Host,
    registry: Registry,
    wanted: list[str],
    executor: HeadlessBlenderExecutor,
    only: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Start builds. `only` limits an asset to some of its representations."""
    storage.require_space(registry)
    # Every asset must compile and be permitted before any run exists.
    plans = []
    for asset_id in dict.fromkeys(wanted):
        plan, version = compiler.compile_asset(registry, asset_id)
        if only and only.get(asset_id):
            plan = compiler.restrict(plan, representations.steps_for(plan, only[asset_id]))
        host.require_groups(plan)
        MANAGER.authorize_plan(registry, plan, executor)
        plans.append((asset_id, plan, version))
    started = []
    for asset_id, plan, version in plans:
        run_id = MANAGER.create(registry, asset_id, plan, version)
        MANAGER.launch(registry, run_id, executor)
        entry = {"asset": asset_id, "run": run_id, "steps": len(plan["steps"])}
        if "partial_of" in plan:
            entry["representations"] = only[asset_id] if only else []
        started.append(entry)
    return {"runs": started}


def own_assets(registry: Registry) -> list[str]:
    """The project's assets without the variants of explorations."""
    variants = explore.ids(registry)
    return [item for item in registry.ids("asset") if item not in variants]


async def rebuild(
    host: Host, registry: Registry, wanted: list[str], executor: HeadlessBlenderExecutor
) -> dict[str, Any]:
    """Build what is stale or damaged. Where only some representations are, only their steps run."""
    blender = await MANAGER.blender_version(executor)
    reports = [MANAGER.staleness(registry, item, blender) for item in wanted]
    building = [item["asset"] for item in reports if MANAGER.open_run(registry, item["asset"])]
    outdated = [
        item["asset"] for item in reports if item["state"] in ("stale", "damaged") and item["asset"] not in building
    ]
    only, kept = {}, {}
    for asset_id in outdated:
        listed = representations.status(registry, asset_id)["representations"]
        plan, _ = compiler.compile_asset(registry, asset_id)
        declared = [item for item in listed if "required" in item]
        # Every output needs a role before a part of the plan can stand for the whole.
        if declared and len(declared) == len(plan["outputs"]):
            changed = [item["representation"] for item in declared if item["state"] != "available"]
            if changed and len(changed) < len(declared):
                only[asset_id] = changed
                kept[asset_id] = [item["representation"] for item in declared if item["state"] == "available"]
    result = start(host, registry, outdated[:MAX_BATCH], executor, only) if outdated else {"runs": []}
    if kept:
        result["kept_representations"] = kept
    if len(outdated) > MAX_BATCH:
        result["remaining"] = len(outdated) - MAX_BATCH
    if building:
        result["already_building"] = building[:10]
    if blocked := [item for item in reports if item["state"] == "blocked"]:
        result["blocked"] = blocked[:10]
    return result


async def stale(host: Host, registry: Registry, asset: str | None, limit: int, offset: int) -> dict[str, Any]:
    try:
        blender = await MANAGER.blender_version(await host.executor("pipeline.run"))
    except (PermissionError, protocol.BridgeError):
        blender = None  # definitions and files can still be compared
    ids = [asset] if asset else own_assets(registry)
    page = ids[offset : offset + limit]
    return {
        "assets": [MANAGER.staleness(registry, item, blender) for item in page],
        "blender_version_compared": blender is not None,
        "total": len(ids),
        "next_offset": offset + len(page) if offset + len(page) < len(ids) else None,
    }


# -- one asset ---------------------------------------------------------------------------


async def _recipes(
    host: Host, scene: Path | None, calls: list[tuple[str, dict]], before: list[dict] | None = None
) -> list[dict]:
    """Run read-only or file-writing recipes on a copy of a scene in memory. The .blend is not saved."""
    executor = await host.executor("pipeline.run")
    host.require_groups({"steps": [{"id": name, "type": "recipe", "recipe": name} for name, _ in calls]})
    inline = executor.policy.allow_inline_code
    operations = list(before or [])
    for name, arguments in calls:
        recipe = get_recipe(name)
        operations.append(
            {
                "recipe": {
                    "id": recipe.id,
                    "code": recipe.source() if inline else None,
                    "script_path": None if inline else str(recipe.path),
                    "args": recipe.arguments(arguments),
                }
            }
        )
    outcome = await executor.execute_command(
        PIPELINE_STEP,
        {"operations": operations, "start_empty": scene is None},
        blend_file=str(scene) if scene else None,
        factory_startup=True,
    )
    return list(outcome["results"][-len(calls) :])


def _built(registry: Registry, asset_id: str, run: str | None = None) -> tuple[str, Path]:
    """A successful run and its last scene."""
    registry.get("asset", asset_id)
    if run is None:
        found = revisions._last_run(registry, asset_id)
        if found is None:
            raise conflict(f"'{asset_id}' has no successful build yet; start one first")
        run = str(found["id"])
    else:
        row = MANAGER._row(registry, run)
        if row["asset_id"] != asset_id or row["status"] != "succeeded":
            raise protocol.InvalidArgumentsError(f"{run} is not a successful build of '{asset_id}'")
    scene = revisions.last_scene(registry, run)
    if scene is None:
        raise conflict(f"The working scene of {run} was pruned; rebuild the asset")
    return run, scene


async def _summary(host: Host, scene: Path) -> dict:
    return (await _recipes(host, scene, [("asset-summary", {})]))[0]


def _meshes(summary: dict) -> list[str]:
    names = [name for name, item in summary["objects"].items() if item["type"] == "MESH" and not item.get("collision")]
    if not names:
        raise conflict("The built scene holds no mesh")
    return sorted(names)


async def measure(host: Host, registry: Registry, kind: str, entity_id: str) -> dict:
    """Measure what a definition holds and keep the numbers for searches."""
    record = registry.get(kind, entity_id)
    if kind == "asset":
        _, scene = _built(registry, entity_id)
        summary = await _summary(host, scene)
    elif kind == "resource" and record["data"]["kind"] in ("mesh", "skeleton"):
        data = record["data"]
        spec = {
            "tag": f"{entity_id}@{record['version']}",
            "path": str(registry.path(data["files"][0]["path"])),
            "names": data.get("names", []),
            "bind": [],
            "weights": "auto",
        }
        summary = (await _recipes(host, None, [("asset-summary", {})], [{"append_resource": spec}]))[0]
    else:
        raise protocol.InvalidArgumentsError("Only assets, and mesh or skeleton resources, can be measured")
    found = {"version": record["version"], **search.condense(summary)}
    registry.add_record("facts", f"{kind}:{entity_id}", found, "current")
    return {"kind": kind, "id": entity_id, **found}


async def snapshot(host: Host, registry: Registry, authorize: Authorize, asset_id: str, data: dict | None) -> dict:
    """Save a revision, with a summary of its scene when headless Blender is available."""
    options = dict(data or {})
    summary, reason = None, None
    if options.pop("summarize", True):
        try:
            _, scene = _built(registry, asset_id)
            summary = await _summary(host, scene)
        except (PermissionError, protocol.BridgeError) as exc:
            reason = str(exc)[:300]
    result = revisions.snapshot(registry, asset_id, options, authorize=authorize, summary=summary)
    if reason:
        result["no_scene_summary"] = reason
    return result


async def diff(host: Host, registry: Registry, asset_id: str, data: dict | None) -> dict:
    """Compare revisions, and with `render` picture both scenes with the same camera and light."""
    report = revisions.diff(registry, asset_id, data)
    if not (data or {}).get("render"):
        return report
    host.policy.require_command("pipeline.run")
    sheets, cells = [], []
    for number, side in enumerate(("from", "to"), 1):
        revision = revisions.resolve(registry, asset_id, report[side])
        if "scene.blend" not in revision["files"]:
            raise conflict(f"{report[side]} was saved without a scene, so it cannot be pictured")
        folder = registry.path(f"working/{asset_id}/.compare/{revision['id']}")
        scene = revisions.materialize(registry, revision, folder, ("scene.blend",))["scene.blend"]
        summary = revision["data"].get("summary") or await _summary(host, scene)
        output = registry.path(f"reviews/{asset_id}-{revision['id']}")
        made = await _sheets(host, scene, _meshes(summary), output, {"modes": ["shaded"]})
        sheets.append(made)
        cells.append({"image": made["sheets"][0]["path"], "label": f"{side} {revision['id']}", "number": number})
    report["pictures"] = await contact_sheet(host, registry, cells, f"{asset_id}-diff")
    return report


async def _sheets(host: Host, scene: Path, objects: list[str], output: Path, options: dict) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    arguments = {"objects": objects, "output_dir": str(output), **options}
    return (await _recipes(host, scene, [("review-sheet", arguments)]))[0]


async def _evidence(host: Host, registry: Registry, asset_id: str, run: str | None, folder: str, data: dict) -> dict:
    """Sheets and measured findings for one build, with the template's own rules checked again."""
    run_id, scene = _built(registry, asset_id, run)
    objects = data.get("objects") or _meshes(await _summary(host, scene))
    options = {name: data[key] for key, name in (("modes", "modes"), ("reference", "path")) if key in data}
    if slot := data.get("reference_slot"):
        plan = MANAGER.plan(registry, run_id)
        if slot not in plan["resources"]:
            raise protocol.InvalidArgumentsError(f"The build has no resource slot '{slot}'")
        options["path"] = str(registry.path(next(iter(plan["resources"][slot]["files"].values()))))
    made = await _sheets(host, scene, objects, registry.path(f"reviews/{folder}"), options)
    findings = [
        {key: item[key] for key in ("check", "severity", "object", "evidence") if item.get(key) is not None}
        for item in made["findings"]
    ]
    readiness = (
        await _recipes(
            host,
            scene,
            [("game-readiness", {"objects": objects[:32], "profile": data.get("profile", "pc_prop")})],
        )
    )[0]
    for item in readiness["objects"]:
        findings += [
            {
                "check": f"readiness-{check['id']}",
                "severity": "error" if check["status"] == "fail" else "warn",
                "object": item["name"],
                "evidence": check["detail"],
            }
            for check in item["checks"]
            if check["status"] in ("warn", "fail")
        ]
    for record in registry.records("evidence", f"asset:{asset_id}"):
        if record["data"]["run"] == run_id:
            findings += [{k: v for k, v in item.items() if v is not None} for item in record["data"]["findings"]]
            break
    return {
        "run": run_id,
        "scene_sha256": file_digest(scene),
        "sheets": [{"mode": item["mode"], "path": item["path"]} for item in made["sheets"]],
        "readiness_profile": data.get("profile", "pc_prop"),
        "findings": findings,
    }


async def _review(
    host: Host, registry: Registry, action: str, asset_id: str, record_id: str | None, data: dict
) -> dict:
    subject = f"asset:{asset_id}"
    if action == "review_start":
        if unknown := sorted(
            set(data)
            - {
                "run",
                "objects",
                "modes",
                "reference",
                "reference_slot",
                "profile",
                "max_attempts",
                "max_minutes",
                "stop_when",
            }
        ):
            raise protocol.InvalidArgumentsError(f"'data' has no '{unknown[0]}'")
        reviews.limits(data)
        if "reference" in data:
            data = {**data, "reference": resources.authorizer(host.policy)(str(data["reference"]))}
        folder = f"{asset_id}-{time.strftime('%Y%m%d-%H%M%S')}"
        evidence = await _evidence(host, registry, asset_id, data.get("run"), f"{folder}/0", data)
        evidence["folder"] = folder
        evidence["options"] = {
            k: data[k] for k in ("objects", "modes", "reference", "reference_slot", "profile") if k in data
        }
        return reviews.start(registry, asset_id, evidence, data)
    found = registry.records("review", subject)
    if action == "review" and record_id is None:
        return {"asset": asset_id, "reviews": [reviews.summary(item, full=False) for item in found[:20]]}
    if record_id is None:
        found = [item for item in found if item["status"] in reviews.OPEN]
        if not found:
            raise protocol.MissingResourceError(f"'{asset_id}' has no open review")
    record = registry.record(record_id, "review") if record_id else found[0]
    if record["subject"] != subject:
        raise protocol.InvalidArgumentsError(f"{record_id} reviews another asset")
    if action == "review":
        return reviews.summary(record)
    if action == "review_update":
        return reviews.update(registry, record, data)
    document = record["data"]
    if action == "review_correct":
        if set(data) - {"definition", "findings", "reason"} or not isinstance(data.get("definition"), dict):
            raise protocol.InvalidArgumentsError(
                "'data' takes definition (the asset's complete new definition), findings and reason"
            )
        reviews.check_budget(record)
        if not data.get("reason"):
            raise protocol.InvalidArgumentsError("Say in 'reason' what the correction is meant to fix")
        executor = await host.executor("pipeline.run")
        # The state before the change is saved first, so any attempt can be taken back.
        saved = revisions.snapshot(registry, asset_id, {"note": f"Before a correction in {record['id']}"})
        current = registry.get("asset", asset_id)
        changed = library.update(
            registry, "asset", asset_id, data["definition"], None, current["version"], resources.authorizer(host.policy)
        )
        started = start(host, registry, [asset_id], executor)["runs"][0]
        document["iterations"].append(
            {
                "attempt": len(document["iterations"]) + 1,
                "reason": str(data["reason"])[:600],
                "findings": data.get("findings", []),
                "before": {"revision": saved["revision"], "version": current["version"]},
                "version": changed["version"],
                "run": started["run"],
            }
        )
        return reviews.summary(registry.update_record(record, status="correcting"))
    # review_check: look at what the last correction built.
    if not document["iterations"] or "after" in document["iterations"][-1]:
        raise conflict("There is no unchecked correction; use 'review_correct' first")
    last = document["iterations"][-1]
    state = MANAGER.status(registry, last["run"])
    if state["status"] in ("pending", "running", "waiting"):
        return {**reviews.summary(record, full=False), "waiting_for": last["run"], "run_status": state["status"]}
    if state["status"] != "succeeded":
        last.update(after={"run": last["run"], "failed": state.get("error")}, fixed=[], new=[], checked_at=time.time())
        return reviews.summary(registry.update_record(record, status="open"))
    evidence = await _evidence(
        host,
        registry,
        asset_id,
        last["run"],
        f"{document['evidence']['folder']}/{last['attempt']}",
        document["evidence"]["options"],
    )
    return reviews.summary(registry.update_record({**record, "data": reviews.merge(document, evidence)}, status="open"))


def _variants(registry: Registry, record: dict) -> dict:
    data = record["data"]
    items = []
    for item in data["variants"]:
        runs = MANAGER.list_runs(registry, item["asset"], 1, 0)["runs"]
        entry = {**item, "status": runs[0]["status"] if runs else "not_built"}
        if runs:
            entry["run"] = runs[0]["run"]
            plan = MANAGER.plan(registry, entry["run"])
            entry["resources"] = {slot: f"{r['id']}@{r['version']}" for slot, r in plan["resources"].items()}
            if entry["status"] == "failed":
                entry["error"] = MANAGER.status(registry, entry["run"]).get("error")
        items.append(entry)
    counts: dict[str, int] = {}
    for entry in items:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    return {
        "exploration": record["id"],
        "parent": f"{data['asset']}@{data['parent_version']}",
        "axes": data["axes"],
        "seed": data["seed"],
        "locked": data["locked"],
        "counts": counts,
        "variants": items,
    }


async def _explore(
    host: Host, registry: Registry, action: str, asset_id: str, record_id: str | None, data: dict
) -> dict:
    if action == "explore":
        executor = await host.executor("pipeline.run")
        budget = data.get("max_mb")
        if budget is not None:
            if isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0:
                raise protocol.InvalidArgumentsError("'max_mb' must be a positive number")
            if (run := revisions._last_run(registry, asset_id)) is not None:
                each = storage._size(registry.path(f"runs/{run['id']}"))
                if each * data.get("count", 12) > budget * storage.MB:
                    raise conflict(
                        f"One build of '{asset_id}' takes {each / storage.MB:.1f} MB, so {data.get('count', 12)} "
                        f"variants would exceed {budget} MB; lower 'count' or raise 'max_mb'"
                    )
        record, made = explore.create(registry, asset_id, data)
        for index in range(0, len(made), MAX_BATCH):
            start(host, registry, made[index : index + MAX_BATCH], executor)
        return _variants(registry, registry.record(record))
    found = registry.records("exploration", f"asset:{asset_id}")
    if record_id is None and not found:
        raise protocol.MissingResourceError(f"'{asset_id}' has no exploration")
    record_row = registry.record(record_id, "exploration") if record_id else found[0]
    if record_row["subject"] != f"asset:{asset_id}":
        raise protocol.InvalidArgumentsError(f"{record_id} explores another asset")
    if action == "variants":
        if data.get("cancel"):
            host.policy.require_command("pipeline.run")
            for item in record_row["data"]["variants"]:
                if run_id := MANAGER.open_run(registry, item["asset"]):
                    await MANAGER.cancel(registry, run_id)
        return _variants(registry, record_row)
    if action == "judge":
        return _variants(registry, explore.judge(registry, record_row, data.get("verdicts")))
    if action == "variant_sheet":
        cells = []
        for item in record_row["data"]["variants"]:
            run = revisions._last_run(registry, item["asset"])
            if run is None:
                continue
            with registry.read() as db:
                rows = db.execute(
                    "SELECT name, path FROM artifacts WHERE run_id = ? AND name LIKE '%.png' ORDER BY name",
                    (run["id"],),
                ).fetchall()
            wanted = data.get("file")
            chosen = next((row for row in rows if wanted in (None, row["name"])), None)
            if chosen:
                path = str(registry.path(chosen["path"]))
                cells.append({"image": path, "label": item["asset"], "number": item["number"]})
        if not cells:
            raise conflict("No finished variant has a picture; give the template a render step")
        return await contact_sheet(host, registry, cells, f"{asset_id}-variants")
    # promote: the chosen variant's parameters become the asset's next version, or a new asset.
    number, target = data.get("number"), data.get("as")
    chosen_variant = next((item for item in record_row["data"]["variants"] if item["number"] == number), None)
    if chosen_variant is None:
        raise protocol.InvalidArgumentsError("Name the variant's 'number'")
    if chosen_variant["verdict"] == "rejected":
        raise conflict(f"Variant {number} was rejected; approve it first")
    if revisions._last_run(registry, chosen_variant["asset"]) is None:
        raise conflict(f"Variant {number} has no successful build, so there is nothing to promote")
    source = registry.get("asset", chosen_variant["asset"])["data"]
    authorize = resources.authorizer(host.policy)
    if target:
        made_asset = library.create(registry, "asset", target, {**source, "title": str(target)}, None, authorize)
        result = {"asset": target, "version": made_asset["version"]}
    else:
        parent = registry.get("asset", asset_id)
        if parent["version"] != record_row["data"]["parent_version"]:
            raise conflict(
                f"'{asset_id}' changed since the exploration (version {record_row['data']['parent_version']} -> "
                f"{parent['version']}); promote it 'as' a new asset, or explore again"
            )
        before = revisions.snapshot(registry, asset_id, {"note": f"Before promoting variant {number}"})
        definition = {**parent["data"], "parameters": source["parameters"]}
        made_asset = library.update(registry, "asset", asset_id, definition, None, parent["version"], authorize)
        result = {"asset": asset_id, "version": made_asset["version"], "previous_revision": before["revision"]}
    after = revisions.snapshot(
        registry, result["asset"], {"note": f"Variant {number} of {record_row['id']}: {chosen_variant['values']}"[:500]}
    )
    chosen_variant["verdict"] = "promoted"
    registry.update_record(record_row)
    return {
        **result,
        "revision": after["revision"],
        "values": chosen_variant["values"],
        "note": "Start a build to publish it",
    }


async def _regions(host: Host, registry: Registry, asset_id: str, data: dict | None) -> dict:
    """The semantic parts of an asset. With data, store a document or read it from the built scene."""
    subject = f"asset:{asset_id}"
    registry.get("asset", asset_id)
    if data:
        host.policy.require_command("pipeline.write")
        if set(data) - {"document", "from_scene", "find"}:
            raise protocol.InvalidArgumentsError("'data' takes document, from_scene or find")
    options = data or {}
    if options.get("document") is not None or options.get("from_scene"):
        run_id, scene = _built(registry, asset_id)
        document = options.get("document")
        if options.get("from_scene"):
            exported = (await _recipes(host, scene, [("semantic-regions", {"operation": "export"})]))[0]
            document = exported["document"]
        if (
            not isinstance(document, dict)
            or document.get("format") != REGIONS_FORMAT
            or not isinstance(document.get("regions"), list)
        ):
            raise protocol.InvalidArgumentsError(f"The document must be of format {REGIONS_FORMAT}")
        ids = [item.get("id") for item in document["regions"] if isinstance(item, dict)]
        if len(set(ids)) != len(document["regions"]) or None in ids:
            raise protocol.InvalidArgumentsError("Every region needs its own 'id'")
        registry.add_record(
            "regions", subject, {"document": document, "run": run_id, "scene_sha256": file_digest(scene)}, "current"
        )
    found = registry.records("regions", subject)
    if not found:
        return {
            "asset": asset_id,
            "regions": [],
            "note": "None stored; use data.from_scene after a semantic-regions step",
        }
    stored = found[0]["data"]
    last = revisions._last_run(registry, asset_id)
    listed = stored["document"]["regions"]
    if wanted := str(options.get("find", "")).lower():
        listed = [
            item
            for item in listed
            if wanted
            in [str(item.get(key, "")).lower() for key in ("id", "label")]
            + [str(a).lower() for a in item.get("aliases", [])]
        ]
    result = {"asset": asset_id, "run": stored["run"], "regions": listed, "stored_versions": len(found)}
    if last and last["id"] != stored["run"]:
        result["unconfirmed"] = f"Built again as {last['id']} since; resolve the regions there before editing by them"
    if wanted and len(listed) > 1:
        result["ambiguous"] = True
    return result


async def _style(host: Host, registry: Registry, authorize: Authorize, data: dict) -> dict:
    """Derive a candidate profile from existing assets, or compare one asset with a profile. Stores nothing."""
    if set(data) - {"assets", "file", "objects", "title", "compare", "sheet"}:
        raise protocol.InvalidArgumentsError("'data' takes assets, file, objects, title, compare and sheet")
    measured: list[dict] = []
    extra = {}
    if data.get("sheet"):
        extra["path"] = str(registry.path(f"reviews/style-{time.strftime('%Y%m%d-%H%M%S')}.png"))
        registry.path("reviews").mkdir(exist_ok=True)
    sources: list[tuple[str, Path, list[str] | None]] = []
    if data.get("file"):
        sources.append(("file", Path(authorize(str(data["file"]))), data.get("objects")))
    for asset_id in data.get("assets", []):
        sources.append((asset_id, _built(registry, asset_id)[1], None))
    if not sources:
        raise protocol.InvalidArgumentsError("Name built 'assets', or a .blend 'file' with its 'objects'")
    for name, scene, objects in sources:
        chosen = objects or _meshes(await _summary(host, scene))
        found = (await _recipes(host, scene, [("style-measure", {"objects": chosen, **extra})]))[0]
        # Assets of one template name their objects alike.
        prefix = f"{name}/" if len(sources) > 1 else ""
        measured += [{**item, "name": prefix + item["name"], "source": name} for item in found["assets"]]
        extra = {} if len(sources) > 1 else extra
    if profile := data.get("compare"):
        settings = registry.get("profile", profile)["data"].get("settings", {})
        return {"profile": profile, "assets": [{"name": m["name"], **style.compare(settings, m)} for m in measured]}
    proposal = style.propose(measured, str(data.get("title", "Inferred style")))
    result = {"summary": style.summarize(measured), "candidate": proposal, "stored": False}
    result["next"] = (
        "Check the candidate, then store it yourself with blender_pipeline_library 'create'; nothing was changed"
    )
    if data.get("sheet"):
        result["sheet"] = str(registry.root / "reviews")
    return result


async def _engine(host: Host, registry: Registry, asset_id: str, data: dict) -> dict:
    """Import an asset's published files into an engine and keep what it reported with their hashes."""
    if set(data) - {"engine", "representations", "expect"}:
        raise protocol.InvalidArgumentsError("'data' takes engine, representations and expect")
    expect = engines.expectations(data.get("expect"))
    registry.get("asset", asset_id)
    current = representations.latest(registry, asset_id)
    keys = [":".join(representations.split(key)) for key in data.get("representations", [])]
    if unknown := [key for key in keys if key not in current]:
        raise protocol.MissingResourceError(f"'{asset_id}' has no '{unknown[0]}'")
    files, origin = {}, {}
    if current:
        for key in keys or list(current):
            path = registry.path(current[key]["path"])
            files[f"{key.replace(':', '-')}{path.suffix}"] = path
            origin[f"{key.replace(':', '-')}{path.suffix}"] = {"representation": key, "sha256": current[key]["sha256"]}
        run_id = next((row["run_id"] for row in current.values() if row["run_id"]), None)
    else:
        run = revisions._last_run(registry, asset_id)
        if run is None:
            raise conflict(f"'{asset_id}' has no successful build yet")
        run_id = run["id"]
        with registry.read() as db:
            for row in db.execute("SELECT * FROM artifacts WHERE run_id = ? AND published = 1", (run_id,)):
                name = row["name"].replace("/", "-")
                files[name] = registry.path(row["path"])
                origin[name] = {"artifact": row["name"], "sha256": row["sha256"]}
    report = await engines.inspect(host.policy, data.get("engine", "godot"), files, expect)
    report["sources"] = {name: origin[name] for name in report["files"]}
    report["run"] = run_id
    for item in report["findings"]:
        item.pop("objective")
    record = registry.add_record("evidence", f"asset:{asset_id}", report, "ok" if report["ok"] else "problems")
    return {"asset": asset_id, "evidence": record, **report}


async def asset_action(
    host: Host,
    registry: Registry,
    authorize: Authorize,
    action: str,
    asset: str | None,
    record: str | None,
    data: dict[str, Any] | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    options = data or {}
    if action == "usage":
        if "max_mb" in options:
            host.policy.require_command("pipeline.write")
            storage.set_budget(registry, options["max_mb"])
        return storage.usage(registry)
    if action == "prune":
        return storage.prune(registry, data)
    if action == "style":
        return await _style(host, registry, authorize, options)
    name = str(require(asset, "asset", action))
    if action == "representations":
        return representations.status(registry, name)
    if action == "represent":
        return representations.register(registry, name, data, authorize)
    if action == "snapshot":
        return await snapshot(host, registry, authorize, name, data)
    if action == "history":
        return revisions.history(registry, name, options.get("branch"), limit, offset)
    if action == "diff":
        return await diff(host, registry, name, data)
    if action == "branch":
        return revisions.branch(registry, name, data)
    if action == "restore":
        return revisions.restore(registry, name, data)
    if action == "regions":
        return await _regions(host, registry, name, data)
    if action == "measure":
        return await measure(host, registry, options.get("kind", "asset"), name)
    if action.startswith("review"):
        return await _review(host, registry, action, name, record, options)
    if action == "engine_check":
        return await _engine(host, registry, name, options)
    if action == "evidence":
        found = registry.records("evidence", f"asset:{name}")[offset : offset + limit]
        return {
            "asset": name,
            "evidence": [{"id": r["id"], "status": r["status"], "at": r["created_at"], **r["data"]} for r in found],
        }
    return await _explore(host, registry, action, name, record, options)


def command_for(action: str) -> str:
    """The policy command an asset action needs."""
    return "pipeline.read" if action in READ else "pipeline.run" if action in RUN else "pipeline.write"
