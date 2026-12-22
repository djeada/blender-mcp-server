"""Execute build plans one step at a time, keeping every decision and result in the registry.

Each Blender step runs in its own headless process, reads the previous checkpoint and writes a new
one, so a failed or interrupted run resumes after its last good step and no file is overwritten.
Outputs are published together, only after every step and check has passed.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.headless import PIPELINE_STEP
from blender_mcp_server.pipeline import compiler, representations, resources
from blender_mcp_server.pipeline.store import OPEN_RUNS, canonical, conflict, digest, file_digest
from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import policy, protocol
from blender_mcp_server.wire import select

if TYPE_CHECKING:
    from collections.abc import Callable

    from blender_mcp_server.headless import HeadlessBlenderExecutor
    from blender_mcp_server.pipeline.store import Registry

HEARTBEAT_SECONDS = 2.0
# A run owned by another server process is abandoned once its heartbeat is this old.
LEASE_SECONDS = 30.0
MAX_BATCH = 20
MAX_PARALLEL_RUNS = 2
MAX_RESULT_BYTES = 16 * 1024
MAX_EVIDENCE_FILES = 8
BUSY_RETRIES = 60
RESUMABLE = ("failed", "cancelled", "interrupted")
SCENE_STEPS = ("recipe", "command", "material", "append")
DELIVERY_STEPS = ("export", "render", "save")


def _material_spec(pinned: dict, root: Path, name: str, objects: list[str]) -> dict[str, Any]:
    """What the add-on needs to build a pinned material: an appended datablock, or maps and a colour."""
    spec: dict[str, Any] = {
        "tag": f"{pinned['id']}@{pinned['version']}",
        "objects": objects,
        "name": name[:63],
    }
    paths = {role: str(root / path) for role, path in pinned["files"].items()}
    if "datablock" in pinned and paths.get("file", "").lower().endswith(".blend"):
        spec.update(blend=paths["file"], datablock=pinned["datablock"])
    else:
        spec["maps"] = {("base_color" if role == "file" else role): path for role, path in paths.items()}
        spec["options"] = pinned.get("data", {}).get("maps", {})
        if "color" in pinned:
            spec["color"] = pinned["color"]
        spec["surface"] = {key: value for key, value in pinned.get("data", {}).items() if key in resources.SURFACE}
    return spec


def _binding(plan: dict, step: dict, results: dict[str, Any]) -> dict:
    pinned = plan["resources"][step["slot"]]
    objects: list[str] = []
    for item in _fill(step["objects"], plan, None, results):
        # An earlier step may return one object name or a list of them.
        objects += [str(name) for name in item] if isinstance(item, list) else [str(item)]
    return {"tag": f"{pinned['id']}@{pinned['version']}", "objects": objects}


def _fill(value: Any, plan: dict, directory: Path | None, results: dict[str, Any], root: Path | None = None) -> Any:
    """Replace the references that only exist while running: pinned files, working folders and results."""
    if isinstance(value, list):
        return [_fill(item, plan, directory, results, root) for item in value]
    if not isinstance(value, dict):
        return value
    if "$step" in value:
        try:
            return select(results[value["$step"]], value["path"])
        except (KeyError, protocol.BridgeError):
            raise protocol.InvalidArgumentsError(
                f"Step '{value['$step']}' returned nothing at '{value['path']}'"
            ) from None
    if "$resource" in value:
        assert root is not None
        return str(root / plan["resources"][value["$resource"]]["files"][value.get("role", "file")])
    if "$workdir" in value:
        assert directory is not None
        return str(directory / value["$workdir"])
    return {key: _fill(item, plan, directory, results, root) for key, item in value.items()}


def check_expectations(expect: dict, result: Any) -> None:
    """A quality gate: every named part of the step's result must satisfy its rule."""
    for path, rule in expect.items():
        try:
            actual = select(result, path)
        except protocol.BridgeError:
            raise protocol.BridgeError("conflict", f"Quality gate: the result has no '{path}'") from None
        rules = rule if isinstance(rule, dict) else {"equals": rule}
        passed = True
        if "equals" in rules:
            passed &= actual == rules["equals"]
        if "in" in rules:
            passed &= actual in rules["in"]
        for key, compare in (("min", lambda a, b: a >= b), ("max", lambda a, b: a <= b)):
            if key in rules:
                passed &= isinstance(actual, (int, float)) and compare(actual, rules[key])
        if not passed:
            raise protocol.BridgeError(
                "conflict", f"Quality gate: '{path}' is {canonical(actual)[:80]}, expected {canonical(rules)[:120]}"
            )


class Step:
    """One compiled step turned into the operations and files of a headless Blender process."""

    def __init__(
        self,
        registry: Registry,
        plan: dict,
        step: dict,
        directory: Path,
        results: dict[str, Any],
        bindings: list[dict],
        executor: HeadlessBlenderExecutor,
    ):
        self.save_to: Path | None = None
        self.primary: Path | None = None
        root = registry.root.resolve()
        kind = step["type"]

        def fill(value: Any) -> Any:
            return _fill(value, plan, directory, results, root)

        if kind == "recipe":
            recipe = get_recipe(step["recipe"])
            inline = executor.policy.allow_inline_code
            # A generator's materials exist, exactly as pinned, before it assigns them to faces.
            self.operations: list[dict] = [
                {"apply_material": _material_spec(plan["resources"][slot], root, plan["resources"][slot]["id"], [])}
                for slot in dict.fromkeys(step.get("materials", {}).values())
            ]
            self.operations.append(
                {
                    "recipe": {
                        "id": recipe.id,
                        "code": recipe.source() if inline else None,
                        "script_path": None if inline else str(recipe.path),
                        "args": recipe.arguments(fill(step["arguments"])),
                    }
                }
            )
        elif kind == "command":
            self.operations = [{"command": step["command"], "params": fill(step["params"])}]
        elif kind == "material":
            pinned = plan["resources"][step["slot"]]
            name = str(fill(step["name"]) or pinned["id"])
            objects = _binding(plan, step, results)["objects"]
            self.operations = [{"apply_material": _material_spec(pinned, root, name, objects)}]
        elif kind == "append":
            pinned = plan["resources"][step["slot"]]
            self.operations = [
                {
                    "append_resource": {
                        "tag": f"{pinned['id']}@{pinned['version']}",
                        "path": str(root / pinned["files"]["file"]),
                        "names": pinned.get("names", []),
                        "bind": _binding(plan, step, results)["objects"],
                        "weights": step["weights"],
                    }
                }
            ]
        else:
            output = directory / step["file"]
            self.primary = output
            self.operations = [{"check_bindings": bindings}] if bindings else []
            if kind == "export":
                command = {"glb": "gltf", "gltf": "gltf", "obj": "obj", "fbx": "fbx"}[step["format"]]
                self.operations.append({"command": f"export.{command}", "params": {"filepath": str(output)}})
            elif kind == "render":
                params = {**fill(step.get("params", {})), "output_path": str(output)}
                self.operations.append({"command": "render.still", "params": params})
            else:
                self.save_to = output
        if kind in SCENE_STEPS:
            self.save_to = directory / "scene.blend"


class RunManager:
    """Runs started by this server process. The registry, not this object, is the record of them."""

    def __init__(self):
        self.instance = uuid.uuid4().hex
        self._tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
        self._closing = False

    def _semaphore(self, limit: int) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._slots is None or self._slots[0] is not loop:
            self._slots = (loop, asyncio.Semaphore(max(1, min(limit, MAX_PARALLEL_RUNS))))
        return self._slots[1]

    @staticmethod
    async def blender_version(executor: HeadlessBlenderExecutor) -> str:
        try:
            process = await asyncio.create_subprocess_exec(
                executor.blender_binary,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await asyncio.wait_for(process.communicate(), 30)
        except (OSError, asyncio.TimeoutError) as exc:
            raise protocol.BridgeError("command_failed", "Cannot run Blender. Install it or set BLENDER_BIN") from exc
        lines = output.decode(errors="replace").splitlines()
        first = next((line for line in lines if line.startswith("Blender ")), None)
        if first is None:
            raise protocol.BridgeError("command_failed", "Blender did not report its version")
        return first.removeprefix("Blender ").strip()

    # -- creating runs -------------------------------------------------------------------

    @staticmethod
    def authorize_plan(registry: Registry, plan: dict, executor: HeadlessBlenderExecutor) -> None:
        """Fail before anything starts if the policy forbids any step."""
        operations: list[dict] = []
        for step in plan["steps"]:
            if step["type"] == "recipe":
                recipe = get_recipe(step["recipe"])
                inline = executor.policy.allow_inline_code
                operations.append({"recipe": {"code": recipe.source() if inline else None}})
                operations += [{"apply_material": {}}] if step.get("materials") else []
                if not inline:
                    policy.require_within(
                        str(recipe.path),
                        executor.policy.script_roots,
                        "Recipes need allow_inline_code, or their directory in script_roots",
                    )
            elif step["type"] == "command":
                operations.append({"command": step["command"]})
            elif step["type"] == "material":
                operations.append({"apply_material": {}})
            elif step["type"] == "append":
                operations.append({"append_resource": {}})
            elif step["type"] == "export":
                command = "gltf" if step["format"] in ("glb", "gltf") else step["format"]
                operations.append({"command": f"export.{command}"})
            elif step["type"] == "render":
                operations.append({"command": "render.still"})
        executor.prepare(PIPELINE_STEP, {"operations": operations}, None)
        if executor.policy.output_roots is not None:
            resources.authorizer(executor.policy)(str(registry.root))

    def create(self, registry: Registry, asset_id: str, plan: dict, asset_version: int) -> str:
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        now = time.time()
        with registry.write() as db:
            db.execute(
                "INSERT INTO runs (id, asset_id, asset_version, status, plan, plan_hash, created_at, updated_at) "
                "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)",
                (run_id, asset_id, asset_version, canonical(plan), plan["hash"], now, now),
            )
            db.executemany(
                "INSERT INTO run_steps (run_id, position, step_id, status) VALUES (?, ?, ?, 'pending')",
                [(run_id, position, step["id"]) for position, step in enumerate(plan["steps"])],
            )
            db.executemany(
                "INSERT OR IGNORE INTO dependencies VALUES (?, ?, ?, ?)",
                [(run_id, item["kind"], item["id"], item["version"]) for item in plan["dependencies"]],
            )
            registry.event(db, "run_created", run_id=run_id, data={"asset": asset_id, "plan_hash": plan["hash"]})
            if plan["overrides"]:
                registry.event(
                    db,
                    "overrides",
                    run_id=run_id,
                    data={"overrides": plan["overrides"], "reason": plan["override_reason"]},
                )
        return run_id

    # -- state ---------------------------------------------------------------------------

    def plan(self, registry: Registry, run_id: str) -> dict:
        """The locked build plan a run was created with."""
        plan: dict = json.loads(self._row(registry, run_id)["plan"])
        return plan

    @staticmethod
    def _row(registry: Registry, run_id: str) -> dict:
        with registry.read() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise protocol.MissingResourceError("Unknown run")
        return dict(row)

    @staticmethod
    def _steps(registry: Registry, run_id: str) -> dict[str, dict]:
        with registry.read() as db:
            rows = db.execute("SELECT * FROM run_steps WHERE run_id = ? ORDER BY position", (run_id,)).fetchall()
        return {row["step_id"]: dict(row) for row in rows}

    @staticmethod
    def _update_run(registry: Registry, run_id: str, status: str, error: str | None = None) -> None:
        with registry.write() as db:
            db.execute(
                "UPDATE runs SET status = ?, error = ?, owner = NULL, pid = NULL, heartbeat = NULL, "
                "cancel_requested = 0, updated_at = ? WHERE id = ?",
                (status, error, time.time(), run_id),
            )
            registry.event(db, f"run_{status}", run_id=run_id, data={"error": error} if error else {})

    @staticmethod
    def _update_step(registry: Registry, run_id: str, step_id: str, **values: Any) -> None:
        columns = ", ".join(f"{name} = ?" for name in values)  # names come from this module only
        with registry.write() as db:
            db.execute(
                f"UPDATE run_steps SET {columns} WHERE run_id = ? AND step_id = ?",
                [*values.values(), run_id, step_id],
            )

    def reconcile(self, registry: Registry) -> None:
        """Mark runs whose server process is gone as interrupted, so they can be resumed."""
        with registry.read() as db:
            rows = db.execute("SELECT * FROM runs WHERE status IN ('pending', 'running')").fetchall()
        for row in rows:
            if row["owner"] is None:
                abandoned = time.time() - row["updated_at"] > LEASE_SECONDS
            elif row["owner"] == self.instance:
                task = self._tasks.get((str(registry.root), row["id"]))
                abandoned = task is None or task.done()
            else:
                abandoned = time.time() - (row["heartbeat"] or 0) > LEASE_SECONDS or not _alive(row["pid"])
            if abandoned:
                with registry.write() as db:
                    changed = db.execute(
                        "UPDATE runs SET status = 'interrupted', owner = NULL, pid = NULL, updated_at = ?, "
                        "error = 'The server stopped before the run finished; use resume' "
                        "WHERE id = ? AND status IN ('pending', 'running') AND owner IS ?",
                        (time.time(), row["id"], row["owner"]),
                    ).rowcount
                    if changed:
                        db.execute(
                            "UPDATE run_steps SET status = 'interrupted' WHERE run_id = ? AND status = 'running'",
                            (row["id"],),
                        )
                        registry.event(db, "run_interrupted", run_id=row["id"])

    def _claim(self, registry: Registry, run_id: str, allowed: tuple[str, ...]) -> None:
        """Take ownership of a run in one transaction, so two processes cannot execute it."""
        placeholders = ",".join("?" * len(allowed))
        with registry.write() as db:
            changed = db.execute(
                f"UPDATE runs SET status = 'pending', owner = ?, pid = ?, heartbeat = ?, error = NULL, "
                f"cancel_requested = 0, updated_at = ? WHERE id = ? AND status IN ({placeholders}) AND owner IS NULL",
                (self.instance, os.getpid(), time.time(), time.time(), run_id, *allowed),
            ).rowcount
        if not changed:
            status = self._row(registry, run_id)["status"]
            raise conflict(f"The run is {status}; this action needs one of: {', '.join(allowed)}", status=status)

    # -- executing -----------------------------------------------------------------------

    def launch(self, registry: Registry, run_id: str, executor: HeadlessBlenderExecutor, allowed=("pending",)) -> None:
        self._claim(registry, run_id, allowed)
        key = (str(registry.root), run_id)
        task = asyncio.create_task(self._drive(registry, run_id, executor))
        self._tasks[key] = task
        task.add_done_callback(lambda done: self._tasks.pop(key, None) if self._tasks.get(key) is done else None)

    async def wait(self, registry: Registry, run_id: str) -> None:
        """Wait for a run this process is executing to stop: finished, waiting for review or failed."""
        if task := self._tasks.get((str(registry.root), run_id)):
            await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def open_run(registry: Registry, asset_id: str) -> str | None:
        placeholders = ",".join("?" * len(OPEN_RUNS))
        with registry.read() as db:
            row = db.execute(
                f"SELECT id FROM runs WHERE asset_id = ? AND status IN ({placeholders}) LIMIT 1",
                (asset_id, *OPEN_RUNS),
            ).fetchone()
        return str(row["id"]) if row else None

    async def _heartbeat(self, registry: Registry, run_id: str, task: asyncio.Task) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            with contextlib.suppress(protocol.BridgeError), registry.write() as db:
                db.execute(
                    "UPDATE runs SET heartbeat = ? WHERE id = ? AND owner = ?", (time.time(), run_id, self.instance)
                )
                row = db.execute("SELECT cancel_requested, owner FROM runs WHERE id = ?", (run_id,)).fetchone()
                if row is None or row["owner"] != self.instance or row["cancel_requested"]:
                    task.cancel()

    async def _drive(self, registry: Registry, run_id: str, executor: HeadlessBlenderExecutor) -> None:
        current = asyncio.current_task()
        assert current is not None
        heartbeat = asyncio.create_task(self._heartbeat(registry, run_id, current))
        try:
            async with self._semaphore(executor.policy.max_jobs):
                await self._execute(registry, run_id, executor)
        except asyncio.CancelledError:
            with registry.write() as db:
                db.execute(
                    "UPDATE run_steps SET status = 'interrupted' WHERE run_id = ? AND status = 'running'", (run_id,)
                )
            if self._closing:
                self._update_run(registry, run_id, "interrupted", "The server stopped; use resume")
            else:
                self._update_run(registry, run_id, "cancelled")
            raise
        except Exception as exc:  # recorded so that a later session can read why
            error = protocol.command_error(exc, None, None)
            message = str(exc) if isinstance(exc, (protocol.BridgeError, ValueError, OSError)) else str(error)
            with registry.write() as db:
                db.execute(
                    "UPDATE run_steps SET status = 'failed', error = ?, completed_at = ? "
                    "WHERE run_id = ? AND status = 'running'",
                    (message[:800], time.time(), run_id),
                )
            self._update_run(registry, run_id, "failed", message[:800])
        finally:
            heartbeat.cancel()

    async def _execute(self, registry: Registry, run_id: str, executor: HeadlessBlenderExecutor) -> None:
        row = self._row(registry, run_id)
        plan = json.loads(row["plan"])
        version = await self.blender_version(executor)
        _require_blender(plan, version)
        with registry.write() as db:
            db.execute("UPDATE runs SET status = 'running', updated_at = ? WHERE id = ?", (time.time(), run_id))
        chain = digest({"server": plan["server_version"], "blender": version})
        scene: Path | None = None
        results: dict[str, Any] = {}
        bindings: list[dict] = []
        records = self._steps(registry, run_id)
        reached: dict[str, dict] = {}
        for position, step in enumerate(plan["steps"]):
            record = records[step["id"]]
            kind = step["type"]
            used = {slot: plan["resources"][slot] for slot in compiler.used_slots(step)}
            reached.update(used)
            if kind in DELIVERY_STEPS:
                used = dict(reached)  # what the scene holds by now
            inputs = {
                "previous": chain,
                "step": {key: value for key, value in step.items() if key not in ("id", "needs")},
                "resources": {
                    slot: {key: item.get(key) for key in ("id", "hashes", "datablock", "color", "data")}
                    for slot, item in used.items()
                },
                "recipe": plan["recipes"].get(step.get("recipe", "")),
            }
            input_hash = digest(inputs)
            if kind == "checkpoint":
                if record["status"] != "succeeded":
                    self._update_step(registry, run_id, step["id"], status="waiting", input_hash=input_hash)
                    self._update_run(registry, run_id, "waiting")
                    return
                continue
            if record["status"] != "succeeded":
                self._check_inputs(registry, plan, step, used)
                await self._run_step(
                    registry, run_id, position, plan, step, input_hash, scene, results, bindings, executor
                )
                record = self._steps(registry, run_id)[step["id"]]
            results[step["id"]] = json.loads(record["result"]) if record["result"] else None
            if kind in SCENE_STEPS:
                scene = registry.path(record["scene_path"])
                # After a step that cannot be repeated exactly, nothing later may be reused from other runs.
                chain = input_hash if step["cacheable"] else digest([input_hash, run_id])
                if kind == "material":
                    bindings.append(_binding(plan, step, results))
                for slot in dict.fromkeys(step.get("materials", {}).values()):
                    pinned = plan["resources"][slot]
                    optional = slot not in step.get("mandatory", [])
                    bindings.append({"tag": f"{pinned['id']}@{pinned['version']}", "objects": [], "optional": optional})
        self._publish(registry, run_id, row["asset_id"], plan, version)
        self._update_run(registry, run_id, "succeeded")

    @staticmethod
    def _check_inputs(registry: Registry, plan: dict, step: dict, used: dict) -> None:
        for slot, pinned in used.items():
            for role, path in pinned["files"].items():
                file = registry.path(path)
                if not file.is_file() or file_digest(file) != pinned["hashes"][role]:
                    raise protocol.BridgeError(
                        "conflict",
                        f"Resource '{pinned['id']}' file '{role}' of slot '{slot}' is missing or was modified. "
                        "Restore it, or register a new version and start a new run",
                    )
        if step["type"] == "recipe":
            source = get_recipe(step["recipe"]).source()
            if hashlib.sha256(source.encode()).hexdigest() != plan["recipes"][step["recipe"]]["sha256"]:
                raise protocol.BridgeError(
                    "conflict", f"Recipe {step['recipe']} changed since this run was planned; start a new run"
                )

    async def _run_step(
        self,
        registry: Registry,
        run_id: str,
        position: int,
        plan: dict,
        step: dict,
        input_hash: str,
        scene: Path | None,
        results: dict[str, Any],
        bindings: list[dict],
        executor: HeadlessBlenderExecutor,
    ) -> None:
        directory = registry.path(f"runs/{run_id}/{position:02d}-{step['id']}")
        # Only this run's own scratch folder for this step: a retry starts it from nothing.
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
        with registry.write() as db:
            db.execute("DELETE FROM artifacts WHERE run_id = ? AND step_id = ?", (run_id, step["id"]))
            db.execute(
                "UPDATE run_steps SET status = 'running', error = NULL, input_hash = ?, attempts = attempts + 1, "
                "started_at = ?, completed_at = NULL WHERE run_id = ? AND step_id = ?",
                (input_hash, time.time(), run_id, step["id"]),
            )
        if step["cacheable"] and self._reuse(registry, run_id, step, input_hash, directory):
            return

        prepared = Step(registry, plan, step, directory, results, bindings, executor)
        params: dict[str, Any] = {"operations": prepared.operations, "start_empty": scene is None}
        if prepared.save_to is not None:
            params["save_to"] = str(prepared.save_to)
        for attempt in range(BUSY_RETRIES):
            try:
                outcome = await executor.execute_command(
                    PIPELINE_STEP, dict(params), blend_file=str(scene) if scene else None, factory_startup=True
                )
                break
            except protocol.BridgeError as exc:
                if exc.code != "busy" or attempt == BUSY_RETRIES - 1:
                    raise
                await asyncio.sleep(1)
        result = outcome["results"][-1] if outcome["results"] else None
        if len(canonical(result)) > MAX_RESULT_BYTES:
            result = {"truncated": True, "keys": sorted(result)[:40] if isinstance(result, dict) else []}
        if "expect" in step:
            check_expectations(step["expect"], result)
        if prepared.primary is not None and not prepared.primary.is_file():
            raise protocol.BridgeError("command_failed", f"Blender did not write {prepared.primary.name}")

        scene_file = prepared.save_to if step["type"] in SCENE_STEPS else None
        if scene_file is not None and not scene_file.is_file():
            raise protocol.BridgeError("command_failed", "Blender did not save the step's checkpoint")
        artifacts = [
            (path.relative_to(directory).as_posix(), path)
            for path in sorted(directory.rglob("*"))
            if path.is_file() and not path.is_symlink() and path != scene_file and not _scratch(path)
        ]
        self._record_step(registry, run_id, step["id"], result, scene_file, artifacts)

    @staticmethod
    def _record_step(
        registry: Registry,
        run_id: str,
        step_id: str,
        result: Any,
        scene: Path | None,
        artifacts: list[tuple[str, Path]],
        reused_from: str | None = None,
    ) -> None:
        files = [
            (run_id, step_id, name, registry.relative(path), file_digest(path), path.stat().st_size)
            for name, path in artifacts
        ]
        scene_path = registry.relative(scene) if scene else None
        scene_sha = file_digest(scene) if scene else None
        with registry.write() as db:
            for entry in files:
                if db.execute("SELECT 1 FROM artifacts WHERE run_id = ? AND name = ?", (run_id, entry[2])).fetchone():
                    raise conflict(f"Two steps wrote a file named {entry[2]}")
                db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, 0)", entry)
            db.execute(
                "UPDATE run_steps SET status = 'succeeded', result = ?, scene_path = ?, scene_sha256 = ?, "
                "completed_at = ? WHERE run_id = ? AND step_id = ?",
                (canonical(result), scene_path, scene_sha, time.time(), run_id, step_id),
            )
            registry.event(
                db,
                "step_reused" if reused_from else "step_succeeded",
                run_id=run_id,
                data={"step": step_id, **({"from_run": reused_from} if reused_from else {})},
            )

    def _reuse(self, registry: Registry, run_id: str, step: dict, input_hash: str, directory: Path) -> bool:
        """Copy an earlier result with identical inputs, if its files are still exactly as recorded."""
        with registry.read() as db:
            candidates = db.execute(
                "SELECT * FROM run_steps WHERE input_hash = ? AND status = 'succeeded' AND run_id != ? "
                "ORDER BY completed_at DESC LIMIT 5",
                (input_hash, run_id),
            ).fetchall()
        for candidate in candidates:
            with registry.read() as db:
                recorded = db.execute(
                    "SELECT * FROM artifacts WHERE run_id = ? AND step_id = ?",
                    (candidate["run_id"], candidate["step_id"]),
                ).fetchall()
            sources = [(item["name"], registry.path(item["path"]), item["sha256"]) for item in recorded]
            scene = None
            if step["type"] in SCENE_STEPS:
                if not candidate["scene_path"]:
                    continue
                scene = directory / "scene.blend"
                sources.append(("scene.blend", registry.path(candidate["scene_path"]), candidate["scene_sha256"]))
            if not all(path.is_file() and file_digest(path) == sha for _, path, sha in sources):
                continue
            copies = []
            for name, source, _ in sources:
                target = directory / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                copies.append((name, target))
            if scene is not None:
                copies = copies[:-1]
            result = json.loads(candidate["result"]) if candidate["result"] else None
            self._record_step(registry, run_id, step["id"], result, scene, copies, candidate["run_id"])
            return True
        return False

    def _publish(self, registry: Registry, run_id: str, asset_id: str, plan: dict, blender: str) -> None:
        """Move every output into place at once. A published folder is never written again."""
        with registry.read() as db:
            artifacts = db.execute("SELECT * FROM artifacts WHERE run_id = ? ORDER BY name", (run_id,)).fetchall()
        names = {item["name"] for item in artifacts}
        for output, spec in plan["outputs"].items():
            if spec["required"] and spec["file"] not in names:
                raise protocol.BridgeError("conflict", f"Required output '{output}' ({spec['file']}) is missing")
        if not artifacts:
            return
        target = registry.path(f"artifacts/{asset_id}/{run_id}")
        staging = target.with_name(f".{run_id}.partial")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        for item in artifacts:
            source = registry.path(item["path"])
            if not source.is_file() or file_digest(source) != item["sha256"]:
                raise protocol.BridgeError("conflict", f"Output {item['name']} changed before it was published")
            destination = staging / item["name"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        approvals = {
            step_id: json.loads(record["result"])
            for step_id, record in self._steps(registry, run_id).items()
            if record["result"] and any(s["id"] == step_id and s["type"] == "checkpoint" for s in plan["steps"])
        }
        manifest = {
            "asset": asset_id,
            "run": run_id,
            "plan_hash": plan["hash"],
            "blender_version": blender,
            "server_version": plan["server_version"],
            "dependencies": plan["dependencies"],
            "resources": {
                slot: {key: item[key] for key in ("id", "version", "hashes")}
                for slot, item in plan["resources"].items()
            },
            "recipes": plan["recipes"],
            "generators": {step["id"]: step["generator"] for step in plan["steps"] if "generator" in step},
            "representations": {
                f"{item['role']}:{item['variant']}": item["file"] for item in plan["outputs"].values() if "role" in item
            },
            "parameters": plan["parameters"],
            "overrides": plan["overrides"],
            "override_reason": plan["override_reason"],
            "approvals": approvals,
            "artifacts": {item["name"]: {"sha256": item["sha256"], "size": item["size"]} for item in artifacts},
            "reproducibility": reproducibility(plan),
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if target.exists():
            shutil.rmtree(target)  # a publication of this same run that was interrupted before being recorded
        os.replace(staging, target)
        with registry.write() as db:
            for item in artifacts:
                db.execute(
                    "UPDATE artifacts SET path = ?, published = 1 WHERE run_id = ? AND name = ?",
                    (registry.relative(target / item["name"]), run_id, item["name"]),
                )
            files = {
                item["name"]: {
                    "path": registry.relative(target / item["name"]),
                    "sha256": item["sha256"],
                    "size": item["size"],
                }
                for item in artifacts
            }
            representations.record_run(registry, db, asset_id, run_id, plan, files)
            registry.event(db, "published", run_id=run_id, data={"directory": registry.relative(target)})

    # -- actions -------------------------------------------------------------------------

    def approve(
        self,
        registry: Registry,
        run_id: str,
        evidence: Any,
        executor: HeadlessBlenderExecutor,
        authorize: Callable[[str], str],
    ) -> None:
        """Record a review of the waiting checkpoint. Approval continues the run; rejection fails it.

        The reviewer is whatever the caller states: the server cannot verify who decided.
        """
        if not isinstance(evidence, dict) or set(evidence) - {"approved", "reviewer", "kind", "notes", "files"}:
            raise protocol.InvalidArgumentsError(
                "'data' takes approved (bool), reviewer, kind ('human' or 'agent'), notes and files"
            )
        approved, reviewer, kind = evidence.get("approved"), evidence.get("reviewer"), evidence.get("kind")
        notes = evidence.get("notes")
        if not isinstance(approved, bool) or kind not in ("human", "agent"):
            raise protocol.InvalidArgumentsError("State 'approved' (true or false) and 'kind' ('human' or 'agent')")
        if not isinstance(reviewer, str) or not reviewer.strip() or not isinstance(notes, str) or not notes.strip():
            raise protocol.InvalidArgumentsError("Name the 'reviewer' and record what was checked in 'notes'")
        files = evidence.get("files", [])
        if not isinstance(files, list) or len(files) > MAX_EVIDENCE_FILES:
            raise protocol.InvalidArgumentsError(f"'files' lists at most {MAX_EVIDENCE_FILES} paths")
        row = self._row(registry, run_id)
        if row["status"] != "waiting":
            raise conflict(f"The run is {row['status']}, not waiting for a review", status=row["status"])
        plan = json.loads(row["plan"])
        records = self._steps(registry, run_id)
        step = next(step for step in plan["steps"] if records[step["id"]]["status"] == "waiting")
        prompt = plan["prompts"][step["prompt"]]
        if prompt["reviewer"] not in ("any", kind):
            raise conflict(f"This checkpoint needs a review of kind '{prompt['reviewer']}'")
        hashed = []
        for raw in files:
            path = Path(authorize(str(raw)))
            if not path.is_file():
                raise protocol.MissingResourceError(f"Evidence file not found: {path.name}")
            hashed.append({"path": str(path), "sha256": file_digest(path)})
        record = {
            "prompt": step["prompt"],
            "approved": approved,
            "reviewer": reviewer.strip()[:100],
            "kind": kind,
            "notes": notes.strip()[:2000],
            "files": hashed,
            "at": time.time(),
        }
        with registry.write() as db:
            changed = db.execute(
                "UPDATE run_steps SET status = ?, result = ?, completed_at = ? "
                "WHERE run_id = ? AND step_id = ? AND status = 'waiting'",
                ("succeeded" if approved else "failed", canonical(record), time.time(), run_id, step["id"]),
            ).rowcount
            if not changed:
                raise conflict("The checkpoint was already reviewed")
            registry.event(db, "reviewed", run_id=run_id, data={"step": step["id"], **record})
        if approved:
            self.launch(registry, run_id, executor, allowed=("waiting",))
        else:
            self._update_run(registry, run_id, "failed", f"Checkpoint '{step['id']}' was rejected: {notes[:300]}")

    def resume(self, registry: Registry, run_id: str, executor: HeadlessBlenderExecutor) -> None:
        """Continue the same locked plan after the last step whose files are still intact."""
        self.reconcile(registry)
        row = self._row(registry, run_id)
        if row["status"] not in RESUMABLE:
            raise conflict(f"The run is {row['status']}; only {', '.join(RESUMABLE)} runs resume", status=row["status"])
        plan = json.loads(row["plan"])
        self.authorize_plan(registry, plan, executor)
        records = self._steps(registry, run_id)
        redo = False
        for step in plan["steps"]:
            record = records[step["id"]]
            intact = record["status"] == "succeeded"
            if intact and record["scene_path"]:
                scene = registry.path(record["scene_path"])
                intact = scene.is_file() and file_digest(scene) == record["scene_sha256"]
            if intact:
                with registry.read() as db:
                    files = db.execute(
                        "SELECT * FROM artifacts WHERE run_id = ? AND step_id = ?", (run_id, step["id"])
                    ).fetchall()
                intact = all(
                    registry.path(item["path"]).is_file() and file_digest(registry.path(item["path"])) == item["sha256"]
                    for item in files
                )
            redo = redo or not intact
            if redo:
                self._update_step(registry, run_id, step["id"], status="pending", error=None, result=None)
        self.launch(registry, run_id, executor, allowed=RESUMABLE)

    async def cancel(self, registry: Registry, run_id: str) -> None:
        self.reconcile(registry)
        row = self._row(registry, run_id)
        if row["status"] in ("succeeded", "cancelled"):
            raise conflict(f"The run already {row['status']}", status=row["status"])
        if task := self._tasks.get((str(registry.root), run_id)):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # A task cancelled before it first ran has recorded nothing.
            if self._row(registry, run_id)["status"] in ("pending", "running"):
                self._update_run(registry, run_id, "cancelled")
            return
        if row["owner"] is not None:  # another process runs it and will see the request
            with registry.write() as db:
                db.execute("UPDATE runs SET cancel_requested = 1 WHERE id = ?", (run_id,))
                registry.event(db, "cancel_requested", run_id=run_id)
            return
        with registry.write() as db:
            db.execute("UPDATE run_steps SET status = 'pending' WHERE run_id = ? AND status = 'waiting'", (run_id,))
        self._update_run(registry, run_id, "cancelled")

    # -- reporting -----------------------------------------------------------------------

    def status(self, registry: Registry, run_id: str, step_id: str | None = None) -> dict:
        self.reconcile(registry)
        row = self._row(registry, run_id)
        plan = json.loads(row["plan"])
        records = self._steps(registry, run_id)
        if step_id is not None:
            record = records.get(step_id)
            if record is None:
                raise protocol.MissingResourceError("The run has no such step")
            return {
                "run": run_id,
                "step": step_id,
                "status": record["status"],
                "attempts": record["attempts"],
                "error": record["error"],
                "result": json.loads(record["result"]) if record["result"] else None,
            }
        result: dict[str, Any] = {
            "run": run_id,
            "asset": row["asset_id"],
            "asset_version": row["asset_version"],
            "status": row["status"],
            "progress": f"{sum(r['status'] == 'succeeded' for r in records.values())}/{len(records)}",
            "steps": [f"{step['id']}:{records[step['id']]['status']}" for step in plan["steps"]],
        }
        if row["error"]:
            result["error"] = row["error"]
            result["failed_step"] = next((k for k, r in records.items() if r["status"] == "failed"), None)
        if row["status"] == "waiting":
            step = next(step for step in plan["steps"] if records[step["id"]]["status"] == "waiting")
            prompt = plan["prompts"][step["prompt"]]
            referenced = {slot: plan["resources"][slot] for slot in prompt["references"] if slot in plan["resources"]}
            result["checkpoint"] = {
                "step": step["id"],
                "instructions": prompt["text"],
                "reviewer": prompt["reviewer"],
                "references": {
                    slot: {
                        "resource": f"{item['id']}@{item['version']}",
                        "files": [str(registry.root / path) for path in item["files"].values()],
                    }
                    for slot, item in referenced.items()
                },
                "work_so_far": self._latest_scene(registry, plan, records),
            }
        with registry.read() as db:
            artifacts = db.execute("SELECT * FROM artifacts WHERE run_id = ? ORDER BY name", (run_id,)).fetchall()
        if artifacts:
            result["artifacts"] = [
                {"name": item["name"], "path": item["path"], "size": item["size"], "published": bool(item["published"])}
                for item in artifacts[:40]
            ]
        return result

    @staticmethod
    def _latest_scene(registry: Registry, plan: dict, records: dict[str, dict]) -> str | None:
        scenes = [records[step["id"]]["scene_path"] for step in plan["steps"] if records[step["id"]]["scene_path"]]
        return str(registry.root / scenes[-1]) if scenes else None

    def list_runs(self, registry: Registry, asset: str | None, limit: int, offset: int) -> dict:
        self.reconcile(registry)
        where, params = ("WHERE asset_id = ?", [asset]) if asset else ("", [])
        with registry.read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM runs {where}", params).fetchone()[0]
            rows = db.execute(
                f"SELECT id, asset_id, status, created_at FROM runs {where} "
                "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return {
            "runs": [
                {"run": r["id"], "asset": r["asset_id"], "status": r["status"], "created_at": r["created_at"]}
                for r in rows
            ],
            "total": total,
            "next_offset": offset + len(rows) if offset + len(rows) < total else None,
        }

    def staleness(self, registry: Registry, asset_id: str, blender: str | None) -> dict:
        """Compare an asset's last good build with what compiling it now would produce."""
        with registry.read() as db:
            run = db.execute(
                "SELECT * FROM runs WHERE asset_id = ? AND status = 'succeeded' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (asset_id,),
            ).fetchone()
        report: dict[str, Any] = {"asset": asset_id, "run": run["id"] if run else None}
        try:
            plan, _ = compiler.compile_asset(registry, asset_id)
        except (protocol.BridgeError, protocol.MissingResourceError) as exc:
            return {**report, "state": "blocked", "reasons": [str(exc)[:300]]}
        if run is None:
            return {**report, "state": "never_built"}
        built = json.loads(run["plan"])
        reasons = []
        if "partial_of" in built:
            # Only some representations were rebuilt last, so each one is judged by its own inputs.
            listed = representations.status(registry, asset_id)["representations"]
            damaged = [item["representation"] for item in listed if item["state"] == "damaged"]
            reasons = [
                f"{item['representation']} is {item['state']}"
                for item in listed
                if item["state"] in ("stale", "missing")
            ]
            if damaged:
                return {**report, "state": "damaged", "reasons": [f"{name} is missing or modified" for name in damaged]}
        elif plan["hash"] != run["plan_hash"]:
            before = {(d["kind"], d["id"]): d["version"] for d in built["dependencies"]}
            for item in plan["dependencies"]:
                old = before.get((item["kind"], item["id"]))
                if old != item["version"]:
                    reasons.append(f"{item['kind']} {item['id']}: version {old} -> {item['version']}")
            reasons += [
                f"recipe {name} changed" for name, spec in plan["recipes"].items() if built["recipes"].get(name) != spec
            ]
            if built["server_version"] != plan["server_version"]:
                reasons.append(f"server {built['server_version']} -> {plan['server_version']}")
            reasons = reasons or ["the resolved build plan differs"]
        published = registry.path(f"artifacts/{asset_id}/{run['id']}/manifest.json")
        if blender and published.is_file():
            used = json.loads(published.read_text(encoding="utf-8"))["blender_version"]
            if used != blender:
                reasons.append(f"Blender {used} -> {blender}")
        with registry.read() as db:
            artifacts = db.execute("SELECT * FROM artifacts WHERE run_id = ?", (run["id"],)).fetchall()
        damaged = [
            item["name"]
            for item in artifacts
            if not registry.path(item["path"]).is_file() or file_digest(registry.path(item["path"])) != item["sha256"]
        ]
        if damaged:
            return {**report, "state": "damaged", "reasons": [f"{name} is missing or modified" for name in damaged[:8]]}
        return {**report, "state": "stale" if reasons else "current", **({"reasons": reasons[:8]} if reasons else {})}

    async def close(self) -> None:
        self._closing = True
        try:
            loop = asyncio.get_running_loop()
            tasks = [task for task in self._tasks.values() if not task.done() and task.get_loop() is loop]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks.clear()
        finally:
            self._closing = False


def _require_blender(plan: dict, version: str) -> None:
    """Refuse a run before its first step if a later recipe needs a newer Blender."""

    def parts(text: str) -> tuple[int, ...]:
        return tuple(int(part) for part in text.split()[0].split(".")[:2])

    for name in plan["recipes"]:
        needed = get_recipe(name).blender_min
        if parts(needed) > parts(version):
            raise protocol.UnsupportedError(f"Recipe {name} needs Blender {needed} or newer; this is {version}")


def reproducibility(plan: dict) -> list[str]:
    """What rebuilding the same plan cannot promise."""
    kinds = {step["type"] for step in plan["steps"]}
    notes = []
    if "render" in kinds:
        notes.append("Rendered pixels can differ between GPUs, drivers and Blender builds")
    if "checkpoint" in kinds:
        notes.append("Checkpoints are recorded judgments and must be reviewed again on each run")
    if any(step["type"] == "recipe" and not step["cacheable"] for step in plan["steps"]):
        notes.append("Baking and painting recipes are run again and may not match bit for bit")
    if kinds & {"export", "save"}:
        notes.append("Exported and saved files may differ in bytes while holding the same content")
    return notes


def _scratch(path: Path) -> bool:
    """Blender's backup and in-progress files."""
    return path.name.startswith(".") or path.suffix in (".blend1", ".blend2") or path.name.endswith("@")


def _alive(pid: int | None) -> bool:
    if pid is None:
        return False
    if os.name != "posix":
        return True  # signal 0 would terminate a process on Windows; the lease decides there
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


MANAGER = RunManager()
