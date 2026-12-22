"""The panel's service and its client: the same policy as the tools, over real processes where that matters."""

import asyncio
import json
import sys
import threading
import time

import pytest

from addon.pipeline_client import ServiceClient
from blender_mcp_server.pipeline import service
from blender_mcp_server.pipeline.runner import MANAGER
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy

from .test_pipeline import FakeBlender, load_example
from .test_pipeline_assets import fixed_blender_version, host  # noqa: F401


@pytest.fixture
def project(tmp_path):
    registry = Registry.create(tmp_path / "game", "Game")
    load_example(registry, "prop")
    return registry


@pytest.mark.asyncio
async def test_a_person_can_create_build_and_follow_an_asset(project):
    executor = FakeBlender()
    caller = host(executor)

    async def ask(method, **params):
        reply = await service.answer(
            caller, json.dumps({"id": 1, "method": method, "project": str(project.root), "params": params}).encode()
        )
        return reply.get("result", reply.get("error"))

    form = await ask("template", id="medieval-crate")
    assert form["parameters"]["size"] == {"type": "number", "minimum": 0.2, "maximum": 3, "default": 1}
    assert set(form["resources"]) == {"wood", "metal"}
    assert (await ask("create", id="chest", data={"template": "medieval-crate", "parameters": {"size": 9}}))[
        "code"
    ] == "invalid_arguments"
    await ask("create", id="chest", data={"template": "medieval-crate", "parameters": {"size": 2}})
    started = await ask("start", assets=["chest"])
    await MANAGER.wait(project, started["runs"][0]["run"])
    assert (await ask("status", run=started["runs"][0]["run"]))["status"] == "succeeded"
    overview = await ask("overview")
    assert overview["recent_runs"][0]["asset"] == "chest"
    assert {item["id"] for item in overview["definitions"]["template"]} == {"medieval-crate", "medieval-post"}
    assert (await ask("asset", action="representations", asset="chest"))["asset"] == "chest"


@pytest.mark.asyncio
async def test_the_service_obeys_the_policy_and_survives_bad_requests(project):
    limited = service.make_host(policy.Policy(allowed_commands=frozenset({"pipeline.read"})))

    async def ask(line):
        return (await service.answer(limited, line))["error"]["code"]

    def request(method, **params):
        return json.dumps({"method": method, "project": str(project.root), "params": params}).encode()

    assert await ask(request("start", assets=["crate-small"])) == "permission_denied"
    assert await ask(request("create", id="x", data={"template": "medieval-crate"})) == "permission_denied"
    assert await ask(request("asset", action="prune")) == "permission_denied"
    for bad in (b"not json", b"[]", request("explode"), json.dumps({"method": "overview", "project": "here"}).encode()):
        assert await ask(bad) in ("invalid_arguments", "unsupported", "permission_denied")
    assert "result" in await service.answer(limited, request("overview"))
    assert project.search("asset")["total"] == 3


@pytest.mark.asyncio
async def test_a_slow_request_does_not_hold_up_the_next(monkeypatch):
    gate = asyncio.Event()

    async def handle(host, request):
        if request["method"] == "slow":
            await gate.wait()
        else:
            gate.set()
        return request["method"]

    monkeypatch.setattr(service, "handle", handle)
    reader, written = asyncio.StreamReader(), []
    reader.feed_data(b'{"id": 1, "method": "slow"}\n{"id": 2, "method": "quick"}\n')
    reader.feed_eof()
    await asyncio.wait_for(service.serve(None, reader, written.append), 5)
    assert [json.loads(line)["id"] for line in written] == [2, 1]


def collect(client, wanted, seconds=20):
    deadline = time.monotonic() + seconds
    while len(wanted) < 1 and time.monotonic() < deadline:
        client.collect()
        time.sleep(0.02)
    assert wanted, client.error
    return wanted.pop()


def test_the_panels_client_talks_to_a_real_service_process(project, monkeypatch):
    monkeypatch.delenv(policy.POLICY_ENV, raising=False)
    client, answers = ServiceClient(), []
    client.request("overview", str(project.root), None, lambda *answer: answers.append(answer))
    assert answers.pop()[1] == "The pipeline service is not running"
    with pytest.raises(OSError, match="Server Python"):
        client.start("python")
    client.start(sys.executable)
    try:
        threads = []

        def done(result, error):
            threads.append(threading.current_thread())
            answers.append((result, error))

        client.request("overview", str(project.root), None, done)
        result, error = collect(client, answers)
        assert error is None and result["name"] == "Game" and threads == [threading.main_thread()]
        client.request("get", str(project.root), {"kind": "asset", "id": "nothing"}, done)
        assert "nothing" in collect(client, answers)[1]
        # Builds are off by default: the policy the service loads decides, not Blender.
        client.request("start", str(project.root), {"assets": ["crate-small"]}, done)
        assert "transport" in collect(client, answers)[1]
        client.request("overview", str(project.root), None, done)
        client._process.kill()
        outcome = collect(client, answers)  # it may have answered just before it was killed
        assert outcome[1] is None or "stopped" in outcome[1]
    finally:
        client.stop()
    assert not client.running and not client.busy
