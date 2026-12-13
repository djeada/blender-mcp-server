"""Bounded access to the packaged guides as tools, resources and a prompt."""

import json
from typing import Annotated, Any, Literal

from pydantic import Field

from blender_mcp_server import knowledge
from blender_mcp_server.app import mcp
from blender_mcp_server.search import matching_words, rank
from blender_mcp_server.shared import protocol
from blender_mcp_server.tools.recipes import search_recipes

Style = Literal["lowpoly", "stylized", "realistic"]
Target = Literal["render", "game"]
Domain = Literal["modeling", "surfacing", "lighting", "scene"]
Engine = Literal["unity", "unreal", "godot"]
MAX_GUIDE_RESULTS = 10
MAX_MATCHED_SECTIONS = 3
MAX_RELATED_RECIPES = 3
DELIVERY_GUIDE = "game-optimization"


def _guide(guide_id: str) -> knowledge.Guide:
    guide = knowledge.guides().get(guide_id)
    if guide is None:
        raise protocol.BridgeError("not_found", "Unknown guide; use blender_guide_search to find guide IDs")
    return guide


def _section(guide: knowledge.Guide, section: str) -> knowledge.Section:
    found = guide.sections.get(section)
    if found is None:
        raise protocol.BridgeError("not_found", f"Unknown section. This guide has: {', '.join(guide.sections)}")
    return found


def _index() -> dict[str, Any]:
    # IDs only, so the index stays small as the library grows. Searching returns titles and summaries.
    domains: dict[str, list[str]] = {}
    for guide in knowledge.guides().values():
        domains.setdefault(guide.domain, []).append(guide.id)
    return {"library_version": knowledge.workflows()["version"], "domains": domains}


def _staged_guides(stage: str | None, style: str | None, target: str | None) -> set[str] | None:
    """Guides that workflow stages use, after the filters. None means no filter was asked for."""
    if stage is None and style is None and target is None:
        return None
    flows = knowledge.workflows()["workflows"]
    stage_ids = sorted({item["id"] for flow in flows for item in flow["stages"]})
    if stage is not None and stage not in stage_ids:
        raise protocol.InvalidArgumentsError(f"Unknown stage. Choose from: {', '.join(stage_ids)}")
    return {
        link.split("#")[0]
        for flow in flows
        for item in flow["stages"]
        if stage in (None, item["id"])
        and (style is None or style in item.get("styles", [style]))
        and (target is None or target in item.get("targets", [target]))
        for link in item["guides"]
    }


def _matched_sections(guide: knowledge.Guide, query: str) -> list[str]:
    """Sections that mention the query's words, so a client can fetch just those."""
    counts = {section.id: len(matching_words(query, section.text)) for section in guide.sections.values()}
    best = sorted((name for name, count in counts.items() if count), key=lambda name: -counts[name])
    return best[:MAX_MATCHED_SECTIONS]


def search_guides(query: str, domain: str | None = None) -> list[str]:
    documents = {
        guide.id: [
            (5, f"{guide.id.replace('-', ' ')} {guide.title}"),
            (4, " ".join(guide.tags)),
            (2, guide.summary),
        ]
        for guide in knowledge.guides().values()
        if domain in (None, guide.domain)
    }
    return [guide_id for guide_id, _ in rank(query, documents)]


@mcp.tool(
    name="blender_guide_search",
    description=(
        "Find offline Blender guides by task, such as 'sword blade' or 'landscape composition'. Returns guide IDs, "
        "summaries, matching sections and recipe IDs, or the index by domain with no arguments. Filter by domain, "
        "workflow stage, style, target or game engine; 'engine' hides other engines' guides and lists its own first."
    ),
)
async def guide_search(
    query: str | None = None,
    domain: str | None = None,
    stage: str | None = None,
    style: Style | None = None,
    target: Target | None = None,
    engine: Engine | None = None,
    limit: Annotated[int, Field(ge=1, le=MAX_GUIDE_RESULTS)] = 5,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict[str, Any]:
    known = sorted({guide.domain for guide in knowledge.guides().values()})
    if domain is not None and domain not in known:
        raise protocol.InvalidArgumentsError(f"Unknown domain. Choose from: {', '.join(known)}")
    staged = _staged_guides(stage, style, target)
    unfiltered = query is None and domain is None and staged is None
    if unfiltered and engine is None:
        return _index()
    candidates = (
        search_guides(query, domain)
        if query is not None
        else [guide.id for guide in knowledge.guides().values() if domain in (None, guide.domain)]
    )
    if engine is not None and staged is not None and DELIVERY_GUIDE in staged:
        # No stage links the engine guides; they are delivery advice wherever that applies.
        staged |= {guide.id for guide in knowledge.guides().values() if engine in guide.engines}
    matches = [guide_id for guide_id in candidates if staged is None or guide_id in staged]
    if engine is not None:
        # Alone, the filter means "what is specific to this engine"; otherwise neutral guides still apply.
        matches = [
            guide_id
            for guide_id in matches
            if engine in _guide(guide_id).engines or (not unfiltered and not _guide(guide_id).engines)
        ]
        matches.sort(key=lambda guide_id: engine not in _guide(guide_id).engines)
    page = matches[offset : offset + limit]
    cards = []
    for guide_id in page:
        guide = _guide(guide_id)
        card: dict[str, Any] = {"id": guide.id, "title": guide.title, "summary": guide.summary}
        if query is not None and (sections := _matched_sections(guide, query)):
            card["matched_sections"] = sections
        cards.append(card)
    result: dict[str, Any] = {
        "guides": cards,
        "total": len(matches),
        "next_offset": offset + len(page) if offset + len(page) < len(matches) else None,
    }
    if query is not None and offset == 0 and (recipes := search_recipes(query)):
        result["related_recipes"] = recipes[:MAX_RELATED_RECIPES]
    return result


@mcp.tool(
    name="blender_guide_get",
    description=(
        "Read a guide. Without 'section', returns its card with the section IDs. Pass a section ID such as "
        "'pattern', 'pitfalls' or 'checks' for that part only, or 'all' for the whole guide."
    ),
)
async def guide_get(guide: str, section: str | None = None) -> dict[str, Any]:
    found = _guide(guide)
    base = {"guide": found.id, "version": found.version}
    if section == "all":
        return {**base, "markdown": found.markdown}
    if section is not None:
        part = _section(found, section)
        return {**base, "section": part.id, "heading": part.heading, "markdown": part.text}
    return {
        **base,
        "title": found.title,
        "summary": found.summary,
        "domain": found.domain,
        "sections": [{"id": part.id, "chars": len(part.text)} for part in found.sections.values()],
        "related": list(found.related),
    }


MAX_STAGE_SUGGESTIONS = 4


def _missing_stage(plan: dict[str, Any], stage: str, ids: list[str], task: str | None, routed: bool) -> str:
    """Say what the chosen plan lacks and where the stage lives, so the client can pass the plan's ID."""
    elsewhere = [flow for flow in knowledge.plans_with_stage(stage, task) if flow != plan["workflow"]]
    if routed:
        message = f"The task was routed to plan '{plan['workflow']}', which has no stage '{stage}'."
    else:
        message = (
            f"Plan '{plan['workflow']}' has no stage '{stage}' for style {plan['style']} and target {plan['target']}."
        )
    message += f" Its stages: {', '.join(ids)}."
    if elsewhere:
        shown = elsewhere[:MAX_STAGE_SUGGESTIONS]
        more = f" and {len(elsewhere) - len(shown)} more" if len(elsewhere) > len(shown) else ""
        message += f" '{stage}' is in {', '.join(shown)}{more}; pass workflow='{shown[0]}' to use it."
    else:
        message += f" No plan has a stage '{stage}'."
    return message


@mcp.tool(
    name="blender_workflow",
    description=(
        "Plan work on a city street, tropical island, single asset or lighting setup. Returns stage IDs plus the "
        "current goal, guide sections, actions and checkpoint. Pass the reply's 'workflow' ID back with 'stage' to "
        "move on, or 'domain' to force modeling, surfacing, lighting or scene."
    ),
)
async def workflow(
    task: Annotated[str | None, Field(min_length=1, max_length=500)] = None,
    style: Style | None = None,
    target: Target | None = None,
    stage: str | None = None,
    domain: Domain | None = None,
    workflow: str | None = None,
) -> dict[str, Any]:
    if task is None and workflow is None:
        raise protocol.InvalidArgumentsError("Pass 'task' to choose a plan, or 'workflow' with a plan ID")
    try:
        plan = knowledge.select_workflow(task, style, target, domain, workflow)
    except ValueError as exc:
        raise protocol.InvalidArgumentsError(str(exc)) from exc
    stages = plan.pop("stages")
    ids = [item["id"] for item in stages]
    if stage is not None and stage not in ids:
        raise protocol.InvalidArgumentsError(_missing_stage(plan, stage, ids, task, workflow is None))
    position = ids.index(stage) if stage is not None else 0
    current = {key: value for key, value in stages[position].items() if key not in {"styles", "targets"}}
    reply = {
        **plan,
        "stage_ids": ids,
        "current": current,
        "next_stage": ids[position + 1] if position + 1 < len(ids) else None,
    }
    if workflow is None and not plan["matched"]:
        # Nothing matched: say so where the client reads, instead of the generic plan's boilerplate summary.
        del reply["summary"]
        if stage is not None:
            reply["note"] = (
                f"Generic '{plan['workflow']}' plan: nothing matched the task. Pass workflow to use another."
            )
        else:
            others = [
                flow["id"]
                for flow in knowledge.workflows()["workflows"]
                if flow["domain"] == plan["domain"] and flow["id"] != plan["workflow"]
            ]
            reply["note"] = (
                f"No specific plan matched, so this is the generic '{plan['workflow']}' plan. "
                f"For another, pass workflow: {', '.join(others)}."
            )
    return reply


@mcp.resource("blender://guides", name="guide-index", mime_type="application/json", description="Modeling guide index")
def guide_index_resource() -> str:
    return json.dumps(_index(), separators=(",", ":"))


@mcp.resource(
    "blender://guides/{guide_id}", name="guide", mime_type="text/markdown", description="One complete modeling guide"
)
def guide_resource(guide_id: str) -> str:
    return _guide(guide_id).markdown


@mcp.resource(
    "blender://guides/{guide_id}/{section}",
    name="guide-section",
    mime_type="text/markdown",
    description="One section of a modeling guide",
)
def guide_section_resource(guide_id: str, section: str) -> str:
    part = _section(_guide(guide_id), section)
    return f"## {part.heading}\n\n{part.text}"


@mcp.prompt(name="blender_modeling_workflow", description="Start a modeling task with a suitable staged workflow.")
def modeling_workflow_prompt(task: str, style: str = "", target: str = "") -> str:
    plan = knowledge.select_workflow(task, style or None, target or None)
    first = plan["stages"][0]
    outline = " -> ".join(stage["id"] for stage in plan["stages"])
    return (
        f"Task: {task}\n"
        f"Suggested workflow: {plan['title']} ({plan['style']}, for {plan['target']}): {outline}.\n"
        f"Start with '{first['id']}': {first['goal']} Done when: {first['checkpoint']}\n"
        f"Guide sections: {', '.join(first['guides'])} (read with blender_guide_get).\n"
        "Work one stage at a time, check each checkpoint with blender_mesh_inspect or blender_view_capture, and get "
        "the next stage from blender_workflow. Adapt the plan when the task calls for it."
    )
