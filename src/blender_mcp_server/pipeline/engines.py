"""Import a built file into a real game engine and report what arrived. Optional and separate from the bridge.

An adapter works in a project it creates in a temporary folder and never touches a game's own project. The engine
runs only if the policy lists its program in `engine_binaries`. What it reports are editor and headless checks:
nothing here measures how a game performs or plays.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from blender_mcp_server.shared import policy

IMPORT_SECONDS = 180
MAX_LOG = 200_000
EXPECT = {"size", "tolerance", "clips", "materials", "colliders", "max_triangles", "skeleton"}


class EngineAdapter(Protocol):
    """What an engine integration provides. `check` imports the files and describes what the engine holds."""

    @property
    def formats(self) -> tuple[str, ...]: ...

    async def version(self, binary: str) -> str: ...

    async def check(self, binary: str, files: dict[str, Path], folder: Path) -> dict[str, Any]: ...


async def _run(command: list[str], seconds: float, folder: Path) -> str:
    """Run an engine and return its log. A hung engine is killed, never left behind."""
    environment = {**os.environ, "XDG_DATA_HOME": str(folder / ".data"), "XDG_CONFIG_HOME": str(folder / ".config")}
    environment["XDG_CACHE_HOME"] = str(folder / ".cache")
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=environment
        )
    except OSError as exc:
        raise protocol.BridgeError("command_failed", "The engine program cannot be started") from exc
    try:
        output, _ = await asyncio.wait_for(process.communicate(), seconds)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise protocol.RequestTimeoutError("execution_timeout", f"The engine did not finish in {seconds:g}s") from exc
    return output.decode(errors="replace")[-MAX_LOG:]


GODOT_CHECK = """extends SceneTree

func _walk(node: Node, found: Array) -> void:
    found.append(node)
    for child in node.get_children():
        _walk(child, found)

func _model(path: String) -> Dictionary:
    var began := Time.get_ticks_usec()
    var packed: Resource = load(path)
    if packed == null or not packed is PackedScene:
        return {"error": "Godot could not import it as a scene"}
    var scene: Node = (packed as PackedScene).instantiate()
    root.add_child(scene)
    var nodes: Array = []
    _walk(scene, nodes)
    var bounds := AABB()
    var first := true
    var triangles := 0
    var draws := 0
    var meshes: Array = []
    var materials := {}
    var unmaterialed: Array = []
    var colliders: Array = []
    var skeletons: Array = []
    var clips := {}
    for node in nodes:
        if node is MeshInstance3D and node.mesh != null:
            var placed: AABB = node.global_transform * node.mesh.get_aabb()
            bounds = placed if first else bounds.merge(placed)
            first = false
            meshes.append(String(node.name))
            for surface in range(node.mesh.get_surface_count()):
                draws += 1
                var arrays: Array = node.mesh.surface_get_arrays(surface)
                var indices = arrays[Mesh.ARRAY_INDEX]
                triangles += (indices.size() if indices != null else arrays[Mesh.ARRAY_VERTEX].size()) / 3
                var material: Material = node.get_active_material(surface)
                if material == null:
                    unmaterialed.append(String(node.name))
                else:
                    materials[material.resource_name] = true
        elif node is CollisionShape3D and node.shape != null:
            colliders.append({"name": String(node.get_parent().name), "shape": node.shape.get_class()})
        elif node is Skeleton3D:
            skeletons.append({"name": String(node.name), "bones": node.get_bone_count()})
        elif node is AnimationPlayer:
            for clip in node.get_animation_list():
                var animation: Animation = node.get_animation(clip)
                var moved := false
                for track in range(animation.get_track_count()):
                    if animation.track_get_key_count(track) < 2:
                        continue
                    var start = animation.track_get_key_value(track, 0)
                    for key in range(1, animation.track_get_key_count(track)):
                        if animation.track_get_key_value(track, key) != start:
                            moved = true
                            break
                    if moved:
                        break
                node.play(clip)
                node.seek(animation.length * 0.5, true)
                clips[String(clip)] = {
                    "seconds": animation.length,
                    "loops": animation.loop_mode != Animation.LOOP_NONE,
                    "tracks": animation.get_track_count(),
                    "moves": moved,
                }
    return {
        "load_ms": (Time.get_ticks_usec() - began) / 1000.0,
        "size": [bounds.size.x, bounds.size.y, bounds.size.z],
        "lowest": bounds.position.y,
        "meshes": meshes, "triangles": triangles, "surfaces": draws,
        "materials": materials.keys(), "without_material": unmaterialed,
        "colliders": colliders, "skeletons": skeletons, "clips": clips,
    }

func _picture(path: String) -> Dictionary:
    var texture: Resource = load(path)
    if texture == null or not texture is Texture2D:
        return {"error": "Godot could not import it as a texture"}
    return {"pixels": [texture.get_width(), texture.get_height()]}

func _initialize() -> void:
    var report := {}
    for file in OS.get_cmdline_user_args():
        var path := "res://" + file
        report[file] = _model(path) if file.get_extension() in ["glb", "gltf", "fbx"] else _picture(path)
    print("MCP_REPORT:" + JSON.stringify(report))
    quit()
"""


class Godot:
    """Godot 4: `--import` builds the resources, then a script instantiates and inspects them."""

    formats = (".glb", ".gltf", ".png")

    async def version(self, binary: str) -> str:
        with tempfile.TemporaryDirectory(prefix="blender-mcp-godot-") as folder:
            lines = (await _run([binary, "--headless", "--version"], 30, Path(folder))).strip().splitlines()
        found = next((line for line in reversed(lines) if re.match(r"\d+\.\d+", line)), "")
        if not found.startswith("4."):
            raise protocol.UnsupportedError(
                f"The Godot adapter needs Godot 4; this reports '{found[:40] or 'nothing'}'"
            )
        return found

    async def check(self, binary: str, files: dict[str, Path], folder: Path) -> dict[str, Any]:
        (folder / "project.godot").write_text('config_version=5\n\n[application]\nconfig/name="mcp-check"\n')
        (folder / "mcp_check.gd").write_text(GODOT_CHECK)
        for name, source in files.items():
            shutil.copyfile(source, folder / name)
        base = [binary, "--headless", "--path", str(folder)]
        began = time.monotonic()
        log = await _run([*base, "--import"], IMPORT_SECONDS, folder)
        seconds = time.monotonic() - began
        log += await _run([*base, "--script", "res://mcp_check.gd", "--", *files], IMPORT_SECONDS, folder)
        line = next((item for item in log.splitlines() if item.startswith("MCP_REPORT:")), None)
        errors = [item.strip()[:300] for item in log.splitlines() if re.match(r"\s*(SCRIPT )?ERROR:", item)]
        if line is None:
            detail = errors[0] if errors else "no error was printed"
            raise protocol.BridgeError("command_failed", f"Godot did not finish the check: {detail}")
        return {
            "files": json.loads(line.removeprefix("MCP_REPORT:")),
            "errors": errors[:20],
            "import_seconds": round(seconds, 2),
        }


ADAPTERS: dict[str, EngineAdapter] = {"godot": Godot()}


def find(configured: policy.Policy, engine: str) -> tuple[EngineAdapter, str]:
    adapter = ADAPTERS.get(engine)
    if adapter is None:
        raise protocol.UnsupportedError(f"No adapter for '{str(engine)[:40]}'. Available: {', '.join(ADAPTERS)}")
    binary = next((path for path in configured.engine_binaries if engine in os.path.basename(path).lower()), None)
    if binary is None:
        raise PermissionError(
            f"Running {engine} is off. List its program in the policy's 'engine_binaries', or in BLENDER_MCP_ENGINES"
        )
    if not os.access(binary, os.X_OK) or not os.path.isfile(binary):
        raise protocol.MissingResourceError(f"The configured {engine} program is not an executable file")
    return adapter, binary


def expectations(data: Any) -> dict:
    expect = data or {}
    if not isinstance(expect, dict) or set(expect) - EXPECT:
        raise protocol.InvalidArgumentsError(f"'expect' takes {', '.join(sorted(EXPECT))}")
    size = expect.get("size")
    if size is not None and (
        not isinstance(size, list) or len(size) != 3 or not all(isinstance(v, (int, float)) and v >= 0 for v in size)
    ):
        raise protocol.InvalidArgumentsError("'size' is the Blender size [x, y, z] in metres")
    return expect


def judge(name: str, seen: dict, expect: dict) -> list[dict]:
    """Findings for one imported file, in the form a review takes."""
    found = []

    def add(check: str, severity: str, evidence: str) -> None:
        found.append(
            {"check": f"engine-{check}", "severity": severity, "object": name, "evidence": evidence, "objective": True}
        )

    if "error" in seen:
        add("import", "error", seen["error"])
        return found
    if "pixels" in seen:
        return found
    if (size := expect.get("size")) is not None:
        # Blender is Z up; a glTF scene arrives Y up, with Blender's Y as depth.
        wanted, tolerance = [size[0], size[2], size[1]], expect.get("tolerance", 0.02)
        if any(
            not math.isclose(a, b, rel_tol=tolerance, abs_tol=0.005) for a, b in zip(seen["size"], wanted, strict=True)
        ):
            turned = math.isclose(seen["size"][1], wanted[2], rel_tol=tolerance) and wanted[1] != wanted[2]
            text = f"size {[round(v, 3) for v in seen['size']]} m, expected {[round(v, 3) for v in wanted]}"
            add("orientation" if turned else "scale", "error", text + (" (lying on its side)" if turned else ""))
    if seen["without_material"]:
        add("materials", "warn", f"surfaces without a material on {', '.join(sorted(set(seen['without_material'])))}")
    for material in expect.get("materials", []):
        if material not in seen["materials"]:
            add(
                "materials",
                "error",
                f"material '{material}' is missing; it has {', '.join(seen['materials']) or 'none'}",
            )
    for clip in expect.get("clips", []):
        if clip not in seen["clips"]:
            add("animation", "error", f"clip '{clip}' is missing; it has {', '.join(seen['clips']) or 'none'}")
    for clip, item in seen["clips"].items():
        if not item["moves"]:
            add("animation", "warn", f"clip '{clip}' plays but nothing in it moves")
    if expect.get("colliders") and len(seen["colliders"]) < expect["colliders"]:
        add("collision", "error", f"{len(seen['colliders'])} collision shapes, expected {expect['colliders']}")
    if expect.get("skeleton") and not seen["skeletons"]:
        add("skeleton", "error", "no skeleton arrived")
    if (most := expect.get("max_triangles")) and seen["triangles"] > most:
        add("triangles", "error", f"{seen['triangles']} triangles, over {most}")
    return found


async def inspect(configured: policy.Policy, engine: str, files: dict[str, Path], expect: dict) -> dict[str, Any]:
    """Import files in a throwaway project and compare what arrived with what was expected."""
    adapter, binary = find(configured, engine)
    usable = {name: path for name, path in files.items() if path.suffix.lower() in adapter.formats}
    if not usable:
        raise protocol.InvalidArgumentsError(
            f"Nothing to check: {engine} takes {', '.join(adapter.formats)} files here"
        )
    version = await adapter.version(binary)
    with tempfile.TemporaryDirectory(prefix="blender-mcp-engine-") as folder:
        report = await adapter.check(binary, usable, Path(folder))
    findings = [item for name, seen in report["files"].items() for item in judge(name, seen, expect)]
    findings += [
        {"check": "engine-log", "severity": "warn", "object": None, "evidence": line, "objective": True}
        for line in report["errors"]
    ]
    return {
        "engine": engine,
        "engine_version": version,
        "files": report["files"],
        "import_seconds": report["import_seconds"],
        "findings": findings,
        "ok": not any(item["severity"] == "error" for item in findings),
        "scope": "Headless import and inspection. Load times are of this machine; no gameplay or frame rate was measured",
    }
