#!/usr/bin/env python3
"""Build the example RPG pack through the MCP server, as an assistant would, and measure it.

    python scripts/rpg_pack.py build/rpg-pack          # needs Blender; the game check needs Godot
    python scripts/rpg_pack.py build/rpg-pack --assets iron-sword guard-shield   # part of it

It starts one server to create the project and build the assets, answering each review as an agent. A second server
then opens the same project, changes the paint of the shields, and rebuilds only what that affects. The results go
into a copy of the Godot sample (examples/godot/rpg-pack), and report.json holds the measurements.

The comparison in the report counts calls and bytes. No language model runs: "without a template" is the calls the
build made in Blender, each sent as its own tool call, which is the least an assistant would need.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "examples" / "godot" / "rpg-pack"
PAINT = "guild-paint"
NEW_PAINT = [0.28, 0.02, 0.03]
BATCH = 3  # builds at the same time


class Client:
    """One server process, counting what goes over the wire."""

    def __init__(self, session: ClientSession, project: Path):
        self.session, self.project = session, str(project)
        self.calls = self.sent = self.received = 0

    async def __call__(self, tool: str, action: str, **arguments) -> dict:
        arguments = {"project": self.project, "action": action, **arguments}
        result = await self.session.call_tool(f"blender_pipeline_{tool}", arguments)
        text = "".join(getattr(item, "text", "") for item in result.content)
        self.calls += 1
        self.sent += len(json.dumps(arguments))
        self.received += len(text)
        if result.isError:
            raise RuntimeError(f"{tool} {action}: {text}")
        return json.loads(text)

    def cost(self) -> dict:
        return {"calls": self.calls, "bytes_sent": self.sent, "bytes_received": self.received}


@contextlib.asynccontextmanager
async def server(project: Path):
    policy = project.parent / "policy.json"
    godot = shutil.which("godot")
    policy.write_text(
        json.dumps(
            {
                "transports": ["headless"],
                "allow_python": True,  # reviewed recipes only: scripts come from this folder, and inline code is off
                "allow_inline_code": False,
                "script_roots": [str(ROOT / "examples" / "library")],
                "output_roots": [str(project.parent)],
                "engine_binaries": [str(Path(godot).resolve())] if godot else [],
            }
        )
    )
    command = StdioServerParameters(
        command=sys.executable,
        args=["-m", "blender_mcp_server.server"],
        env={**os.environ, "BLENDER_MCP_POLICY_FILE": str(policy)},
    )
    log = (project.parent / "server.log").open("a")
    async with stdio_client(command, errlog=log) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield Client(session, project)
    log.close()


async def finish(client: Client, runs: dict[str, str]) -> dict[str, dict]:
    """Wait for the runs, and answer their reviews. The waiting itself is not counted as calls an assistant makes."""
    done: dict[str, dict] = {}
    while len(done) < len(runs):
        for asset, run in runs.items():
            if asset in done:
                continue
            counted = client.calls, client.sent, client.received
            status = await client("run", "status", run=run)
            if status["status"] in ("queued", "running", "pending"):
                client.calls, client.sent, client.received = counted
            elif status["status"] == "waiting":
                review = {
                    "approved": True,
                    "kind": "agent",
                    "reviewer": "scripts/rpg_pack.py",
                    "notes": "Answered by the script so the build can run alone. Nobody looked at it.",
                }
                await client("run", "approve", run=run, data=review)
            else:
                done[asset] = status
                print(f"  {asset}: {status['status']} {status.get('error') or ''}", flush=True)
        await asyncio.sleep(0.5)
    return done


async def build(client: Client, assets: list[str]) -> dict[str, dict]:
    done: dict[str, dict] = {}
    for index in range(0, len(assets), BATCH):
        some = assets[index : index + BATCH]
        started = await client("run", "start", assets=some)
        done.update(await finish(client, runs_of(started)))
    return done


def runs_of(started: dict) -> dict[str, str]:
    return {item["asset"]: item["run"] for item in started["runs"]}


def outdated(report: dict) -> list[str]:
    return sorted(item["asset"] for item in report["assets"] if item["state"] not in ("current", "never_built"))


def published(project: Path, status: dict) -> Path:
    return project / "artifacts" / status["asset"] / status["run"]


def hashes(folder: Path) -> dict[str, str]:
    return {
        str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def make_game(project: Path, built: dict[str, dict], target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(GAME, target, ignore=shutil.ignore_patterns(".godot", "pack"))
    for asset, status in built.items():
        for path in published(project, status).rglob("*"):
            if path.suffix in (".png", ".json") and path.name != "manifest.json":
                copy = target / "pack" / asset / path.relative_to(published(project, status))
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, copy)


def check_game(target: Path) -> dict | str:
    godot = shutil.which("godot")
    if godot is None:
        return "skipped: godot is not on PATH"
    run = subprocess.run(
        [godot, "--headless", "--path", str(target), "--", "--check"], capture_output=True, text=True, timeout=120
    )
    line = next((line for line in run.stdout.splitlines() if line.startswith("PACK_REPORT:")), None)
    errors = [line for line in (run.stdout + run.stderr).splitlines() if "ERROR" in line]
    if line is None or errors:
        raise RuntimeError(f"The game did not load the pack: {errors[:3] or run.stderr[-400:]}")
    return json.loads(line.removeprefix("PACK_REPORT:"))


async def main(options: argparse.Namespace) -> int:
    folder = Path(options.folder).resolve()
    project = folder / "hollowmoor"
    if project.exists():
        sys.exit(f"{project} exists; name another folder or delete it first")
    folder.mkdir(parents=True, exist_ok=True)
    report: dict = {"environment": {"platform": platform.platform(), "python": platform.python_version()}}
    began = time.monotonic()

    async with server(project) as client:
        await client("project", "init", name="Hollowmoor")
        example = await client("library", "examples", id="rpg-pack")
        assets = []
        for item in example["definitions"]:
            await client(
                "library", "create", kind=item["kind"], id=item["id"], data=item["data"], tags=item.get("tags")
            )
            if item["kind"] == "asset":
                assets.append(item["id"])
        wanted = options.assets or assets
        if unknown := sorted(set(wanted) - set(assets)):
            sys.exit(f"No asset {', '.join(unknown)}. The pack has {', '.join(assets)}")
        define = client.cost()
        print("Building", ", ".join(wanted), flush=True)
        built = await build(client, wanted)
        report["builds"] = {
            asset: {"status": status["status"], "error": status.get("error")} for asset, status in built.items()
        }
        report["seconds_to_build"] = round(time.monotonic() - began)
        report["cost"] = {"define": define, "total": client.cost()}
        failed = [asset for asset, status in built.items() if status["status"] != "succeeded"]
        if failed:
            print(json.dumps(report["builds"], indent=2))
            return 1

    before = {asset: hashes(published(project, status)) for asset, status in built.items()}
    print("Starting a second server on the same project", flush=True)
    async with server(project) as client:
        fresh = await client("run", "stale")
        paint = await client("library", "get", kind="resource", id=PAINT)
        paint_data = {**paint["data"], "color": NEW_PAINT}
        await client("library", "update", kind="resource", id=PAINT, data=paint_data, version=paint["version"])
        stale = await client("run", "stale")
        rebuilt = await finish(client, runs_of(await client("run", "rebuild", assets=wanted)))
        report["change"] = {
            "resource": f"{PAINT} color",
            "stale_before": outdated(fresh),
            "stale_after": outdated(stale),
            "rebuilt": {asset: status["status"] for asset, status in rebuilt.items()},
            "kept_unchanged": sorted(
                asset
                for asset, status in built.items()
                if asset not in rebuilt and hashes(published(project, status)) == before[asset]
            ),
            "stale_at_the_end": outdated(await client("run", "stale")),
        }
        steps = {}
        for asset in wanted:
            plan = await client("run", "plan", asset=asset)
            steps[asset] = len(plan["steps"])
        report["reuse"] = {
            "calls_per_asset_from_a_template": 2,
            "calls_without_a_template": steps,
            "note": "Counted, not measured with a model: the build's own steps, one call each and no mistakes.",
        }
    built.update(rebuilt)
    if set(assets) == set(built):
        make_game(project, built, folder / "game")
        report["game"] = check_game(folder / "game")
        print(f"Play it: godot --path {folder / 'game'}")
    (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", help="new folder for the project, the game and report.json")
    parser.add_argument("--assets", nargs="+", metavar="ID", help="build only these")
    try:
        sys.exit(asyncio.run(main(parser.parse_args())))
    except Exception as error:
        while getattr(error, "exceptions", None):  # task groups wrap the one that matters
            error = error.exceptions[0]
        if not isinstance(error, RuntimeError):
            raise
        sys.exit(f"Stopped: {error}")
