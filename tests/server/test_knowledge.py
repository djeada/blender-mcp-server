"""The packaged guides: structure, links, discovery, bounds and MCP access. No Blender needed."""

import contextlib
import json
from unittest.mock import AsyncMock

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from blender_mcp_server import knowledge
from blender_mcp_server.app import mcp
from blender_mcp_server.capabilities import GROUPS, TOOL_GROUPS, Exposure
from blender_mcp_server.connection import BlenderConnection
from blender_mcp_server.recipes import catalog
from blender_mcp_server.server import main  # noqa: F401  (importing registers every tool)
from blender_mcp_server.tools.knowledge import guide_search, search_guides

REQUIRED_TOPICS = {
    "box-modeling",
    "organic-modeling",
    "base-mesh-deformation",
    "sculpting-remeshing",
    "retopology",
    "hard-surface",
    "curves",
    "geometry-nodes",
    "modular-modeling",
    "anatomy-proportions",
    "uv-unwrapping",
    "pbr-materials",
    "rigging",
    "game-optimization",
}
SECTIONS = {"use-when", "avoid-when", "tradeoffs", "pattern", "pitfalls", "checks"}


def test_every_required_topic_has_every_part():
    guides = knowledge.guides()
    assert set(guides) >= REQUIRED_TOPICS | {"bridge-scripting"}
    for guide in guides.values():
        assert set(guide.sections) >= SECTIONS, guide.id
        assert guide.version >= 1 and guide.title and len(guide.summary) <= 160
        assert guide.python_blocks(), f"{guide.id} has no tested pattern"
        assert all(section.text for section in guide.sections.values()), guide.id
        assert set(guide.related) <= set(guides), guide.id
        for block in guide.python_blocks():
            compile(block, guide.id, "exec")


def test_guides_stay_small_enough_to_load_one_at_a_time():
    for guide in knowledge.guides().values():
        assert len(guide.markdown) <= 7_000, guide.id
        assert all(len(section.text) <= 4_000 for section in guide.sections.values()), guide.id


def test_guides_only_mention_tools_that_exist():
    import re

    # Names that look like tools but are prose or placeholders.
    for guide in knowledge.guides().values():
        for name in re.findall(r"`(blender_[a-z_]+)", guide.markdown):
            assert name in TOOL_GROUPS, f"{guide.id} mentions unknown tool {name}"


def test_workflow_links_resolve():
    data = knowledge.workflows()
    ids = [flow["id"] for flow in data["workflows"]]
    assert len(ids) == len(set(ids)) and "general" in ids
    for flow in data["workflows"]:
        assert flow["default_style"] in data["styles"]
        stage_ids = [stage["id"] for stage in flow["stages"]]
        assert len(stage_ids) == len(set(stage_ids)), flow["id"]
        earlier = set()
        for stage in flow["stages"]:
            assert stage["goal"] and stage["checkpoint"]
            assert set(stage.get("styles", data["styles"])) <= set(data["styles"])
            assert set(stage.get("targets", data["targets"])) <= set(data["targets"])
            assert set(stage["actions"]) <= set(TOOL_GROUPS), (flow["id"], stage["id"])
            for link in stage["guides"]:
                guide, section = link.split("#")
                assert section in knowledge.guides()[guide].sections, link
            assert set(stage.get("recipes", [])) <= set(catalog()), (flow["id"], stage["id"])
            assert set(stage.get("requires", [])) <= earlier, (flow["id"], stage["id"])
            earlier.add(stage["id"])
        for style in data["styles"]:
            for target in data["targets"]:
                assert knowledge.select_workflow(flow["title"], style, target)["stages"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("orc", {"anatomy-proportions", "organic-modeling"}),
        ("sword", {"hard-surface", "box-modeling", "curves"}),
        ("house", {"modular-modeling", "box-modeling"}),
    ],
)
def test_a_subject_finds_its_guides_without_loading_the_library(query, expected):
    found = search_guides(query)
    assert expected <= set(found[: len(expected) + 1]), found
    assert len(found) < len(knowledge.guides()) / 2


@pytest.mark.parametrize(
    ("task", "workflow", "style", "target"),
    [
        ("Make a low poly orc for my Unity game", "creature", "lowpoly", "game"),
        ("a photorealistic dragon for a film still", "creature", "realistic", "render"),
        ("model a sword", "weapon-prop", "stylized", "render"),
        ("cartoon houses for a mobile game", "building", "stylized", "game"),
        ("a robot arm machine", "hard-surface-prop", "realistic", "render"),
        ("something abstract", "general", "stylized", "render"),
    ],
)
def test_workflow_selection_is_deterministic(task, workflow, style, target):
    plan = knowledge.select_workflow(task)
    assert (plan["workflow"], plan["style"], plan["target"]) == (workflow, style, target)
    assert plan == knowledge.select_workflow(task)
    assert plan["matched"] is (workflow != "general")


def _stages(task, **options):
    return [stage["id"] for stage in knowledge.select_workflow(task, **options)["stages"]]


def test_style_and_target_choose_the_techniques():
    lowpoly = _stages("orc", style="lowpoly", target="game")
    realistic = _stages("orc", style="realistic", target="render")
    assert {"high-detail", "retopology"}.isdisjoint(lowpoly) and "delivery" in lowpoly
    assert {"high-detail", "retopology"} <= set(realistic) and "delivery" not in realistic
    sculpt = next(s for s in knowledge.select_workflow("orc", "realistic")["stages"] if s["id"] == "high-detail")
    assert sculpt["optional"] is True  # sculpting is never mandatory
    with pytest.raises(ValueError, match="Unknown style"):
        knowledge.select_workflow("orc", style="baroque")


@pytest.fixture
def serve(monkeypatch):
    send = AsyncMock(side_effect=AssertionError("knowledge must not need Blender"))
    monkeypatch.setattr(BlenderConnection, "send_command", send)

    @contextlib.asynccontextmanager
    async def connect(profile):
        monkeypatch.setattr(mcp, "exposure", Exposure.create(profile))
        mcp._mcp_server._tool_cache.clear()
        async with create_connected_server_and_client_session(mcp) as client:
            await client.list_tools()
            yield client

    return connect


async def _text(client, tool, arguments, limit=8_000):
    result = await client.call_tool(tool, arguments)
    assert not result.isError, result.content[0].text
    assert len(result.content[0].text.encode()) <= limit, (tool, arguments)
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_guides_through_tools_with_bounded_responses(serve):
    async with serve("standard") as client:
        index = await _text(client, "blender_guide_search", {}, 2_000)
        assert sum(len(items) for items in index["domains"].values()) == len(knowledge.guides())
        found = await _text(client, "blender_guide_search", {"query": "orc", "limit": 3}, 1_000)
        assert [item["id"] for item in found["guides"]] == search_guides("orc")[:3]
        assert "markdown" not in json.dumps(found)
        paged = await _text(client, "blender_guide_search", {"domain": "modeling", "limit": 4}, 1_500)
        assert paged["next_offset"] == 4 and paged["total"] > 4
        for guide in knowledge.guides().values():
            card = await _text(client, "blender_guide_get", {"guide": guide.id}, 1_200)
            assert {section["id"] for section in card["sections"]} == set(guide.sections)
        pattern = await _text(client, "blender_guide_get", {"guide": "box-modeling", "section": "pattern"}, 3_000)
        assert "extrude_face_region" in pattern["markdown"] and "## Pitfalls" not in pattern["markdown"]
        for arguments in ({"guide": "nope"}, {"guide": "curves", "section": "nope"}):
            result = await client.call_tool("blender_guide_get", arguments)
            assert result.structuredContent["error"]["code"] == "not_found"


@pytest.mark.asyncio
async def test_a_compact_client_gets_one_orc_stage_at_a_time(serve):
    async with serve("compact") as client:
        await client.call_tool("blender_capability_describe", {"actions": ["blender_workflow"]})

        async def stage(**arguments):
            return await _text(
                client,
                "blender_capability_invoke",
                {"action": "blender_workflow", "arguments": {"task": "low poly orc for a game", **arguments}},
                1_200,
            )

        first = await stage()
        assert first["current"]["id"] == "proportions" and first["next_stage"] == "blockout"
        blockout = await stage(stage="blockout")
    assert blockout["current"]["guides"] == ["organic-modeling#pattern", "organic-modeling#pitfalls"]
    assert "rigging#pattern" not in json.dumps(blockout) and "uv-unwrapping" not in json.dumps(blockout)


@pytest.mark.asyncio
async def test_resources_and_prompt(serve):
    async with serve("compact") as client:
        resources = (await client.list_resources()).resources
        assert [str(resource.uri) for resource in resources] == ["blender://guides"]
        templates = (await client.list_resource_templates()).resourceTemplates
        assert sorted(template.uriTemplate for template in templates) == [
            "blender://guides/{guide_id}",
            "blender://guides/{guide_id}/{section}",
        ]
        index = json.loads((await client.read_resource("blender://guides")).contents[0].text)
        assert index["library_version"] == knowledge.workflows()["version"] == 8
        whole = (await client.read_resource("blender://guides/rigging")).contents[0]
        assert whole.mimeType == "text/markdown" and whole.text == knowledge.guides()["rigging"].markdown
        section = (await client.read_resource("blender://guides/rigging/checks")).contents[0]
        assert section.text.startswith("## Checks")
        with pytest.raises(Exception, match="rror"):
            await client.read_resource("blender://guides/missing")
        prompts = (await client.list_prompts()).prompts
        assert [prompt.name for prompt in prompts] == ["blender_modeling_workflow"]
        prompt = await client.get_prompt("blender_modeling_workflow", {"task": "a sword"})
    text = prompt.messages[0].content.text
    assert "Weapon or hand-held prop" in text and len(text) < 900


@pytest.mark.asyncio
async def test_search_points_to_exact_sections_and_recipes(serve):
    async with serve("standard") as client:
        found = await _text(client, "blender_guide_search", {"query": "voxel remesh", "limit": 2}, 1_200)
        first = found["guides"][0]
        assert first["id"] == "sculpting-remeshing" and "pattern" in first["matched_sections"]
        assert len(first["matched_sections"]) <= 3
        scatter = await _text(client, "blender_guide_search", {"query": "scatter trees"}, 2_000)
        assert "scatter-objects" in scatter["related_recipes"] and len(scatter["related_recipes"]) <= 3


@pytest.mark.asyncio
async def test_search_filters_by_stage_style_and_target(serve):
    async with serve("standard") as client:

        async def ids(**arguments):
            found = await _text(client, "blender_guide_search", {"limit": 10, **arguments})
            return {guide["id"] for guide in found["guides"]}, found

        uvs, _ = await ids(stage="uvs")
        assert uvs == {"uv-unwrapping"}
        lowpoly, _ = await ids(query="creature", style="lowpoly")
        realistic, _ = await ids(query="creature", style="realistic")
        assert "retopology" not in lowpoly and {"sculpting-remeshing", "retopology"} & realistic
        first, found = await ids(style="stylized", limit=4)
        assert found["total"] > 4 and found["next_offset"] == 4
        second, _ = await ids(style="stylized", limit=4, offset=4)
        assert not first & second
        result = await client.call_tool("blender_guide_search", {"stage": "nope"})
        assert result.structuredContent["error"]["code"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_compact_orc_blockout_comes_with_recipe_ids_and_no_other_documents(serve):
    async with serve("compact") as client:
        await client.call_tool("blender_capability_describe", {"actions": ["blender_workflow"]})
        result = await client.call_tool(
            "blender_capability_invoke",
            {"action": "blender_workflow", "arguments": {"task": "orc blockout", "stage": "blockout"}},
        )
    text = result.content[0].text
    assert len(text) < 1_000 and json.loads(text)["current"]["recipes"] == [
        "humanoid-base-mesh",
        "create-mesh",
        "loft-loops",
        "sweep-profile",
    ]
    for unrelated in ("anatomy-proportions", "uv-unwrapping", "rigging#", "light", "markdown"):
        assert unrelated not in text


def test_default_resources_and_prompts_are_small():
    for flow in knowledge.workflows()["workflows"]:
        from blender_mcp_server.tools.knowledge import modeling_workflow_prompt

        assert len(modeling_workflow_prompt(flow["title"], target="game")) < 1_000


TEXTURING_TOPICS = {
    "stylized-texturing",
    "procedural-materials",
    "texture-mapping",
    "material-layering",
    "organic-surfaces",
    "hard-materials",
    "texture-pipeline",
}
LIGHTING_TOPICS = {
    "lighting-fundamentals",
    "lighting-mood",
    "environment-lighting",
    "lighting-exposure",
    "lighting-composition",
    "lighting-diagnosis",
    "render-engines",
}


def test_texturing_and_lighting_topics_are_packaged():
    assert set(knowledge.guides()) >= TEXTURING_TOPICS | LIGHTING_TOPICS
    assert {knowledge.guides()[name].domain for name in LIGHTING_TOPICS} == {"lighting"}


@pytest.mark.parametrize(
    ("task", "workflow", "unrelated"),
    [
        ("texture a stylized orc", "character-surfacing", ("hard-materials", "lighting-", "anatomy-proportions")),
        ("rusty metal prop", "metal-surfacing", ("organic-surfaces", "lighting-mood", "rigging")),
        ("realistic wood", "wood-surfacing", ("organic-surfaces", "material-layering", "rigging")),
        ("light an orc portrait", "portrait-lighting", ("hard-materials", "interior", "uv-unwrapping")),
        ("light a metal prop", "product-lighting", ("organic-surfaces", "uv-unwrapping", "rigging")),
        ("light a night interior", "night-lighting", ("organic-surfaces", "uv-unwrapping", "rigging")),
    ],
)
def test_surfacing_and_lighting_tasks_get_distinct_small_stages(task, workflow, unrelated):
    plan = knowledge.select_workflow(task)
    assert plan["workflow"] == workflow and plan["matched"]
    first = json.dumps(plan["stages"][0])
    assert len(first) < 700
    assert not [name for name in unrelated if name in first]


@pytest.mark.parametrize(
    ("task", "domain", "workflow"),
    [
        ("ultra realistic city street scene with fog at night", "scene", "street-scene"),
        ("a realistic scene of a forest clearing", "scene", "landscape-scene"),
        ("model a realistic city street with textures and lights", "scene", "street-scene"),
        ("Please build and texture a rainy streetscape", "scene", "street-scene"),
        ("At dusk, make a city block, wet asphalt and glowing shops", "scene", "street-scene"),
        ("build a stylized seaside scene with a material palette", "scene", "coastal-scene"),
        ("Can you create a tropical island under bright sunlight?", "scene", "tropical-island-scene"),
        ("build a tropical island with forest, coastal cliffs and beaches", "scene", "tropical-island-scene"),
        ("generate a mountain landscape with detailed rock shaders", "scene", "landscape-scene"),
        ("Build a forest clearing based on a photo, with dappled light", "scene", "landscape-scene"),
        ("Make a cinematic render of a beach lined with palms", "scene", "coastal-scene"),
        ("make a sandy beach and add a sky", "scene", "coastal-scene"),
        ("create a forest with light shafts and moss textures", "scene", "landscape-scene"),
        ("For a game, build a stylized seaside town with timber houses", "scene", "coastal-scene"),
        ("create a full scene with a courtyard and warm evening light", "scene", "general-scene"),
        ("light a foggy city street at night", "lighting", "night-lighting"),
        ("Please relight the existing island scene", "lighting", "exterior-lighting"),
        ("texture a beach scene with reference lighting", "surfacing", "general-surfacing"),
        ("adjust the exposure in our current landscape", "lighting", "exterior-lighting"),
        ("change the material on the beach", "surfacing", "general-surfacing"),
        ("model a beach hut on a tropical island", "modeling", "building"),
        ("build a kitchen island", "modeling", "general"),
        ("model a car parked on a city street", "modeling", "hard-surface-prop"),
        ("rig a car so the wheels turn", "modeling", "rigging"),
        ("model a city", "scene", "street-scene"),
    ],
)
def test_whole_scenes_and_mechanical_rigs_are_routed(task, domain, workflow):
    plan = knowledge.select_workflow(task)
    assert (plan["domain"], plan["workflow"]) == (domain, workflow)


def test_scene_routing_keeps_explicit_options():
    task = "model a realistic city street with low poly trees, textured walls and sun lighting"
    assert knowledge.select_workflow(task)["style"] == "realistic"
    assert knowledge.select_workflow(task, style="stylized", target="game")["style"] == "stylized"
    assert knowledge.select_workflow(task, style="stylized", target="game")["target"] == "game"
    assert knowledge.select_workflow(task, domain="modeling")["workflow"] == "building"
    assert knowledge.select_workflow(task, domain="lighting")["domain"] == "lighting"
    assert knowledge.select_workflow(task, domain="surfacing")["domain"] == "surfacing"
    assert knowledge.select_workflow("relight a city street", domain="scene")["workflow"] == "street-scene"


@pytest.mark.asyncio
async def test_compact_clients_can_discover_environment_workflows(serve):
    instructions = mcp._mcp_server.create_initialization_options().instructions
    assert instructions and all(
        name in instructions for name in ("blender_workflow", "blender_guide_get", "blender_capability_search")
    )
    async with serve("compact") as client:
        found = await _text(client, "blender_capability_search", {"query": "plan a tropical island environment"})
        first = found["actions"][0]
        assert first["action"] == "blender_workflow" and not first["advertised"]
        await client.call_tool("blender_capability_describe", {"actions": [first["action"]]})
        plan = await _text(
            client,
            "blender_capability_invoke",
            {"action": first["action"], "arguments": {"task": "make a tropical island with palms and sun lighting"}},
            900,
        )
        preview = await _text(
            client,
            "blender_capability_invoke",
            {
                "action": first["action"],
                "arguments": {
                    "task": "make a tropical island with palms and sun lighting",
                    "stage": "blockout-preview",
                },
            },
            900,
        )
    assert plan["domain"] == "scene" and plan["workflow"] == "tropical-island-scene"
    assert plan["current"]["id"] == "plan"
    assert "markdown" not in plan["current"]
    assert preview["current"]["requires"] == ["camera"]
    assert preview["current"]["max_revisions"] == 2
    assert "blender_render_still" in preview["current"]["actions"]


@pytest.mark.parametrize(
    ("task", "workflow", "layout_guide"),
    [
        (
            "Model a realistic city street with brick, asphalt and midday light",
            "street-scene",
            "scene-building#pattern",
        ),
        ("Create a wet city street at night with shop lights and fog", "street-scene", "scene-building#pattern"),
        (
            "Build a mountain landscape with a forest, rock and hazy light",
            "landscape-scene",
            "landscape-composition#pattern",
        ),
        ("Make a rocky coastline with wet sand and an ocean horizon", "coastal-scene", "coastal-terrain#pattern"),
        (
            "Create a tropical island with a lagoon, palms and midday sun",
            "tropical-island-scene",
            "coastal-terrain#pattern",
        ),
        ("Build a full indoor scene with a focal table and window light", "general-scene", "scene-building#pattern"),
    ],
)
def test_environment_plans_test_the_shot_before_building_and_surface_in_order(task, workflow, layout_guide):
    plan = knowledge.select_workflow(task)
    assert plan["workflow"] == workflow
    stages = {stage["id"]: stage for stage in plan["stages"]}
    order = list(stages)
    assert order[:4] == ["plan", "layout", "camera", "blockout-preview"]
    assert layout_guide in stages["layout"]["guides"]
    assert order[-4:] == ["lighting", "atmosphere", "review", "render"]
    material_stages = ["assets", "palette", "uvs", "textures", "materials", "weathering", "detail"]
    assert [stage for stage in order if stage in material_stages] == material_stages
    for name in ("plan", "blockout-preview", "materials", "review", "render"):
        assert "blender_project_save" in stages[name]["actions"]
    assert {stage_id for stage_id, stage in stages.items() if stage.get("max_revisions") == 2} == {
        "blockout-preview",
        "review",
    }
    if workflow == "street-scene":
        assert order[4] == "buildings"
        assert {"street-block", "building", "facade-detail"} <= set(stages["buildings"]["recipes"])
        assert "street-furniture" in stages["assets"]["recipes"]
        assert stages["weathering"]["recipes"] == [
            "place-decals",
            "layered-material",
        ]  # street weathering, not the shared one
    assert "fog-volume" in stages["atmosphere"]["recipes"]


def test_environment_plans_keep_prerequisites_after_style_and_target_filtering():
    for flow in knowledge.workflows()["workflows"]:
        if flow["domain"] != "scene":
            continue
        for style in knowledge.workflows()["styles"]:
            for target in knowledge.workflows()["targets"]:
                plan = knowledge.select_workflow(flow["title"], style, target)
                assert plan["workflow"] == flow["id"]
                stages = {stage["id"]: stage for stage in plan["stages"]}
                earlier = set()
                for stage_id, stage in stages.items():
                    assert set(stage.get("requires", ())) <= earlier
                    earlier.add(stage_id)
                assert ("weathering" in stages) is (style == "realistic")
                assert ("delivery" in stages) is (target == "game")
                assert stages["uvs"]["optional"]


def test_environment_guides_are_discoverable():
    for query, expected in [
        ("environment art direction", "environment-art"),
        ("landscape composition", "landscape-composition"),
        ("coastal terrain", "coastal-terrain"),
        ("photorealism review", "environment-review"),
        ("procedural terrain heightfield erosion", "terrain-modeling"),
        ("scatter vegetation and rocks", "ecosystem-scattering"),
        ("ocean waves shoreline foam", "ocean-shoreline"),
    ]:
        assert search_guides(query, "scene")[0] == expected
    # The sky guide is a lighting guide, found by weather words with or without the domain.
    for query in ("golden hour sun azimuth overcast clouds sky weather", "sunset", "physical sky"):
        assert search_guides(query, "lighting")[0] == search_guides(query)[0] == "sky-weather", query
    for query in (
        "street facade balcony decals puddle cracks furniture",
        "manhole drain curb wear",
        "z-fighting decal",
    ):
        assert search_guides(query, "scene")[0] == search_guides(query)[0] == "street-detail", query
    assert (
        search_guides("scatter palm trees on terrain")[0] == "ecosystem-scattering"
    )  # the street guide stays specific
    assert search_guides("fog")[0] == "atmosphere"


def test_landscape_workflows_name_the_recipes_that_build_them():
    expected = {
        "tropical-island-scene": {"terrain", "ocean-surface", "vegetation", "rock-variants"},
        "coastal-scene": {"terrain", "ocean-surface", "rock-variants"},
        "landscape-scene": {"terrain", "vegetation", "rock-variants"},
    }
    for workflow, recipes in expected.items():
        flow = next(item for item in knowledge.workflows()["workflows"] if item["id"] == workflow)
        plan = knowledge.select_workflow(flow["title"])
        stages = {stage["id"]: stage for stage in plan["stages"]}
        assert "terrain" in stages["layout"]["recipes"]
        assert recipes <= set(stages["assets"]["recipes"]), workflow
        assert stages["palette"]["recipes"] == ["terrain-material"]
        assert "scatter-on-surface" in stages["detail"]["recipes"]
        # Outdoor scenes get the sky recipes in their lighting and atmosphere stages; the shared ones stay generic.
        assert stages["lighting"]["recipes"] == ["sky-weather"]
        assert {"fog-volume", "cloud-layer"} <= set(stages["atmosphere"]["recipes"])
    street = knowledge.select_workflow("Model a realistic city street with brick, asphalt and midday light")
    street_recipes = {name for stage in street["stages"] for name in stage.get("recipes", [])}
    assert not street_recipes & {"terrain", "terrain-material", "scatter-on-surface", "ocean-surface"}
    assert not street_recipes & {"sky-weather", "cloud-layer"}


def test_domains_keep_modeling_requests_unchanged():
    for task, workflow in [
        ("model a wooden chair", "hard-surface-prop"),
        ("wood cabin", "building"),
        ("sword", "weapon-prop"),
        ("rig a creature", "creature"),
    ]:
        assert knowledge.select_workflow(task)["workflow"] == workflow, task
    assert knowledge.select_workflow("sword", domain="surfacing")["workflow"] == "general-surfacing"
    assert knowledge.select_workflow("sword", domain="lighting")["workflow"] == "general-lighting"
    assert knowledge.select_workflow("sword", domain="animation")["workflow"] == "general-animation"
    with pytest.raises(ValueError, match="Unknown domain"):
        knowledge.select_workflow("sword", domain="unknown")


@pytest.mark.parametrize(
    ("symptom", "expected"),
    [
        ("flat lighting", "lighting-diagnosis"),
        ("crushed shadows", "lighting-diagnosis"),
        ("blown highlights", "lighting-diagnosis"),
        ("noisy render", "render-engines"),
        ("glare on glossy surface", "lighting-diagnosis"),
    ],
)
def test_symptoms_find_corrective_guidance(symptom, expected):
    assert expected in search_guides(symptom)[:2]


def test_every_lighting_symptom_has_a_first_change():
    table = knowledge.guides()["lighting-diagnosis"].sections["tradeoffs"].text.lower()
    for symptom in ("flat", "crushed shadows", "blown highlights", "noisy", "washed out", "glare", "scale"):
        assert symptom in table, symptom
    assert "one variable at a time" in table


def test_lighting_examples_never_hardcode_power():
    """Light power depends on distance and scale, so examples must compute it."""
    import re

    for guide in knowledge.guides().values():
        for block in guide.python_blocks():
            assert not re.search(r"\.energy\s*=\s*[0-9.]+\s*(#.*)?$", block, re.MULTILINE), guide.id
    units = knowledge.guides()["lighting-fundamentals"].sections["tradeoffs"].text
    assert "P / (4πd²)" in units and "P / (πd²)" in units and "W/m²" in units


def test_procedural_texturing_guides_state_the_gltf_limit():
    for name in sorted(TEXTURING_TOPICS | {"pbr-materials"}):
        guide = knowledge.guides()[name]
        if any("ShaderNodeTex" in block for block in guide.python_blocks()):
            assert "glTF" in guide.markdown and ("not export" in guide.markdown or "do not export" in guide.markdown), (
                name
            )


def test_knowledge_group_needs_no_bridge_commands():
    assert all(commands == () for commands in GROUPS["knowledge"].tools.values())


@pytest.mark.asyncio
async def test_the_engine_filter_returns_only_that_engines_advice():
    alone = await guide_search(engine="godot")
    assert [card["id"] for card in alone["guides"]] == ["engine-godot"]
    for engine in ("unity", "unreal", "godot"):
        found = await guide_search(query="export collision normal map", engine=engine, limit=10)
        ids = [card["id"] for card in found["guides"]]
        assert ids[0] == f"engine-{engine}", ids
        assert [guide for guide in ids if guide.startswith("engine-")] == [f"engine-{engine}"]
        assert any(not knowledge.guides()[guide].engines for guide in ids), "neutral guides still apply"


@pytest.mark.asyncio
async def test_the_engine_filter_combines_with_stage_and_target():
    delivery = await guide_search(stage="delivery", engine="unreal", limit=10)
    assert delivery["guides"][0]["id"] == "engine-unreal"
    assert not {"engine-unity", "engine-godot"} & {card["id"] for card in delivery["guides"]}
    uvs = await guide_search(stage="uvs", engine="unreal", limit=10)
    assert "engine-unreal" not in {card["id"] for card in uvs["guides"]}


def test_only_engine_guides_declare_engines():
    declared = {guide.id: guide.engines for guide in knowledge.guides().values() if guide.engines}
    assert declared == {f"engine-{name}": (name,) for name in ("unity", "unreal", "godot")}


ISLAND_BRIEF = (
    "Tropical island cove matching a reference image: sandy beach, clear turquoise shallow water with submerged "
    "rocks, granite boulders, jungle-covered rocky hill, coconut palms, blue sky with cumulus clouds, midday sun"
)


@pytest.mark.parametrize(
    "task",
    [
        ISLAND_BRIEF,
        "Tropical island cove matching a reference image",
        "tropical island cove",
        "Build a tropical island cove like the photo",
        "a tropical island resembling Bora Bora",
    ],
)
def test_a_shorter_or_reworded_island_brief_reaches_the_same_plan(task):
    # The cove and the "matching a reference image" tail used to hide the island from the router, so only the
    # long brief, which happened to end in "beach", found its plan.
    plan = knowledge.select_workflow(task, "realistic", "render")
    assert (plan["domain"], plan["workflow"], plan["matched"]) == ("scene", "tropical-island-scene", True)


@pytest.mark.parametrize(
    ("task", "domain", "workflow"),
    [
        ("a calm harbor at dawn", "scene", "coastal-scene"),
        ("a reef and a cove with turquoise water", "scene", "coastal-scene"),
        ("a jungle canyon", "scene", "landscape-scene"),
        ("model a lake house", "modeling", "building"),
        ("model a beach hut like a shed", "modeling", "building"),
    ],
)
def test_coves_and_other_places_are_scenes_but_things_named_after_them_are_not(task, domain, workflow):
    plan = knowledge.select_workflow(task)
    assert (plan["domain"], plan["workflow"]) == (domain, workflow)


def test_a_plan_id_skips_routing_and_keeps_the_plans_own_defaults():
    plan = knowledge.select_workflow("sword", workflow="tropical-island-scene")
    assert (plan["domain"], plan["workflow"], plan["matched"]) == ("scene", "tropical-island-scene", True)
    assert "layout" in [stage["id"] for stage in plan["stages"]]
    creature = next(flow for flow in knowledge.workflows()["workflows"] if flow["id"] == "creature")
    assert knowledge.select_workflow(None, workflow="creature")["style"] == creature["default_style"] != "lowpoly"
    assert knowledge.select_workflow(None, "lowpoly", "game", workflow="creature")["style"] == "lowpoly"
    assert knowledge.select_workflow(None, workflow="general")["matched"] is False
    assert (
        knowledge.select_workflow("anything", workflow="general-scene", domain="scene")["workflow"] == "general-scene"
    )
    with pytest.raises(ValueError, match="Unknown workflow 'nope'. Choose from: creature,"):
        knowledge.select_workflow("sword", workflow="nope")
    with pytest.raises(ValueError, match="in the scene domain, not lighting"):
        knowledge.select_workflow("sword", domain="lighting", workflow="street-scene")


def test_plans_with_a_stage_are_ordered_by_the_task():
    assert knowledge.plans_with_stage("layout", ISLAND_BRIEF)[0] == "tropical-island-scene"
    assert knowledge.plans_with_stage("layout", "a rainy streetscape")[0] == "street-scene"
    assert knowledge.plans_with_stage("coastal-layout") == []  # stage IDs are the resolved ones
    assert knowledge.plans_with_stage("nope", "island") == []


@pytest.mark.asyncio
async def test_stage_calls_follow_the_plan_id_not_the_wording(serve):
    async with serve("full") as client:
        first = await _text(
            client, "blender_workflow", {"task": ISLAND_BRIEF, "style": "realistic", "target": "render"}
        )
        assert first["workflow"] == "tropical-island-scene" and first["current"]["id"] == "plan"
        for task in (None, "Tropical island cove matching a reference image", "an unrelated sentence about swords"):
            arguments = {"workflow": first["workflow"], "stage": "layout", "style": "realistic", "target": "render"}
            reply = await _text(client, "blender_workflow", {**arguments, **({"task": task} if task else {})}, 1_200)
            assert reply["workflow"] == "tropical-island-scene" and reply["current"]["id"] == "layout"
            assert reply["stage_ids"] == first["stage_ids"] and reply["next_stage"] == "camera"
            assert "note" not in reply


@pytest.mark.asyncio
async def test_a_stage_the_routed_plan_lacks_names_that_plan_and_the_ones_that_have_it(serve):
    async with serve("full") as client:
        result = await client.call_tool("blender_workflow", {"task": "model a sword", "stage": "layout"})
        message = result.structuredContent["error"]["message"]
        assert result.structuredContent["error"]["code"] == "invalid_arguments"
        assert "routed to plan 'weapon-prop'" in message and "'layout' is in " in message
        assert "pass workflow='" in message
        # Ranked by the task, so an island brief points at the island plan whatever plan it was routed to.
        result = await client.call_tool(
            "blender_workflow", {"task": ISLAND_BRIEF, "workflow": "general", "stage": "layout"}
        )
        message = result.structuredContent["error"]["message"]
        assert "Plan 'general' has no stage 'layout'" in message
        assert "pass workflow='tropical-island-scene'" in message
        # A plan ID the client chose is not blamed on routing.
        assert "routed" not in message
        result = await client.call_tool("blender_workflow", {"workflow": "creature", "stage": "nonexistent"})
        assert "No plan has a stage 'nonexistent'" in result.structuredContent["error"]["message"]


@pytest.mark.asyncio
async def test_unknown_ids_and_missing_arguments_are_rejected_with_the_valid_choices(serve):
    async with serve("full") as client:
        result = await client.call_tool("blender_workflow", {"task": "a sword", "workflow": "pirate-cove"})
        error = result.structuredContent["error"]
        assert error["code"] == "invalid_arguments"
        assert all(flow in error["message"] for flow in ("creature", "tropical-island-scene", "general-lighting"))
        result = await client.call_tool("blender_workflow", {"stage": "layout"})
        assert result.structuredContent["error"]["code"] == "invalid_arguments"
        assert "'task'" in result.structuredContent["error"]["message"]
        result = await client.call_tool("blender_workflow", {"workflow": "street-scene", "domain": "lighting"})
        assert "not lighting" in result.structuredContent["error"]["message"]


@pytest.mark.asyncio
async def test_a_generic_fallback_says_so_in_the_reply(serve):
    async with serve("full") as client:
        fallback = await _text(client, "blender_workflow", {"task": "something abstract"})
        assert fallback["workflow"] == "general" and fallback["matched"] is False
        assert "No specific plan matched" in fallback["note"] and "creature" in fallback["note"]
        assert "general'" in fallback["note"] and "general," not in fallback["note"] and "summary" not in fallback
        staged = await _text(client, "blender_workflow", {"task": "something abstract", "stage": "materials"})
        assert staged["workflow"] == "general" and "nothing matched" in staged["note"]
        matched = await _text(client, "blender_workflow", {"task": "low poly orc for a game"})
        assert matched["matched"] is True and "note" not in matched
        chosen = await _text(client, "blender_workflow", {"workflow": "general"})
        assert chosen["workflow"] == "general" and "note" not in chosen


def test_the_island_review_measures_against_the_reference_and_other_scenes_keep_the_plain_review():
    island = knowledge.select_workflow("a tropical island matching a reference image", "realistic", "render")
    review = next(stage for stage in island["stages"] if stage["id"] == "review")
    assert {"blender_reference_set", "blender_reference_compare"} <= set(review["actions"])
    assert "save_regions" in review["checkpoint"] and "region_set" in review["checkpoint"]
    assert review["requires"] == ["lighting"] and review["max_revisions"] == 2
    ids = [stage["id"] for stage in island["stages"]]
    assert ids.index("review") < ids.index("render")
    coast = knowledge.select_workflow("a calm harbor at dawn", "realistic", "render")
    plain = next(stage for stage in coast["stages"] if stage["id"] == "review")
    assert "blender_reference_compare" not in plain["actions"]


@pytest.mark.parametrize(
    ("task", "workflow", "recipe"),
    [
        ("make an eight direction sprite sheet of a knight", "sprite-sheet", "sprite-atlas"),
        ("pixel art sprites for a game", "sprite-sheet", "sprite-render"),
        ("make a sprite sheet of my character walk cycle and idle loop", "sprite-sheet", "sprite-atlas"),
        ("retarget an animation clip between characters", "retarget-animation", "humanoid-retarget"),
        ("retarget a character walk cycle with root motion", "retarget-animation", "humanoid-retarget"),
        ("transfer motion between two rigs", "retarget-animation", "humanoid-retarget"),
        ("animate a character walk cycle", "character-animation", "animation-check"),
        ("fix the character's walk loop", "character-animation", "animation-check"),
        ("animate a spinning cube", "general-animation", "render-frames"),
        ("render frames for a turntable", "general-animation", "render-frames"),
    ],
)
def test_animation_plans_use_reviewed_recipes(task, workflow, recipe):
    plan = knowledge.select_workflow(task)
    assert plan["domain"] == "animation" and plan["workflow"] == workflow
    assert any(recipe in stage.get("recipes", ()) for stage in plan["stages"])
    if workflow == "sprite-sheet":
        assert plan["target"] == "game"
        assert [stage["id"] for stage in plan["stages"]] == ["subject", "motion", "frames", "atlas"]


def test_a_client_edit_does_not_mutate_shared_stages():
    changed = knowledge.select_workflow(None, workflow="product-lighting")
    next(stage for stage in changed["stages"] if stage["id"] == "refine")["guides"].clear()
    another = knowledge.select_workflow(None, workflow="portrait-lighting")
    assert next(stage for stage in another["stages"] if stage["id"] == "refine")["guides"]


def test_suggested_layouts_resolve_and_belong_to_stage_actions():
    from importlib.resources import files

    presets = json.loads((files(knowledge) / "lighting_rigs.json").read_text())
    for plan in knowledge.workflows()["workflows"]:
        for stage in plan["stages"]:
            for name, args in stage.get("suggested_arguments", {}).items():
                assert name in stage["actions"]
                if name == "blender_lighting_rig_apply":
                    assert args["rig"] in presets
                    assert set(args.get("ratios", {})) <= set(presets[args["rig"]])
