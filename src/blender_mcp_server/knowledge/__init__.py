"""The packaged modeling guides and workflows, readable offline.

Guides are Markdown files with a JSON header. Each '##' heading is a section that can be
retrieved on its own. Nothing here needs Blender, a network or a language model.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

from blender_mcp_server.search import words

_HEADER = re.compile(r"\A<!--\s*(\{.*?\})\s*-->\s*", re.DOTALL)
_REQUEST_PREFACE = re.compile(
    r"^(?:(?:please|(?:can|could|would) you|help me|i (?:want|need|would like)(?: (?:you )?to)?|how (?:do i|to))\s+"
    r"|(?:for|at|in)\s+[^,\n]+,\s*)+",
    re.IGNORECASE,
)
_SCENE_DEPICTION = re.compile(r"\b(?:render|visuali[sz]ation|diorama|shot|still) (?:of|showing)\s+", re.IGNORECASE)
_SCENE_DETAILS = re.compile(
    r"[,;\n]|\s+(?:complete with|filled with|lined with|full of|set in|surrounded by|based on|inspired by|"
    r"with|featuring|showing|including|using|matching|resembling|like|similar to|copying|reproducing|"
    r"at|in|on|near|beside|along|under|by|during|around|from|for|of|to|that)\s+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Section:
    id: str
    heading: str
    text: str


@dataclass(frozen=True)
class Guide:
    id: str
    version: int
    domain: str
    title: str
    summary: str
    tags: tuple[str, ...]
    related: tuple[str, ...]
    sections: dict[str, Section]
    markdown: str
    engines: tuple[str, ...] = ()  # empty means the advice does not depend on the engine

    def python_blocks(self) -> list[str]:
        return re.findall(r"^```python\n(.*?)^```$", self.markdown, re.DOTALL | re.MULTILINE)


def _slug(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def parse_guide(guide_id: str, source: str) -> Guide:
    header = _HEADER.match(source)
    if header is None:
        raise ValueError(f"Guide {guide_id} has no JSON header")
    metadata = json.loads(header.group(1))
    markdown = source[header.end() :]
    sections: dict[str, Section] = {}
    heading: str | None = None
    lines: list[str] = []
    fenced = False

    def close():
        if heading is not None:
            slug = _slug(heading)
            if slug in sections:
                raise ValueError(f"Guide {guide_id} repeats the section {slug}")
            sections[slug] = Section(slug, heading, "\n".join(lines).strip())

    for line in markdown.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        if line.startswith("## ") and not fenced:
            close()
            heading, lines = line[3:].strip(), []
        else:
            lines.append(line)
    close()
    return Guide(
        guide_id,
        metadata["version"],
        metadata["domain"],
        metadata["title"],
        metadata["summary"],
        tuple(metadata["tags"]),
        tuple(metadata["related"]),
        sections,
        markdown,
        tuple(metadata.get("engines", ())),
    )


@cache
def guides() -> dict[str, Guide]:
    directory = files(__name__) / "guides"
    names = sorted(entry.name for entry in directory.iterdir() if entry.name.endswith(".md"))
    return {name[:-3]: parse_guide(name[:-3], (directory / name).read_text(encoding="utf-8")) for name in names}


@cache
def workflows() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((files(__name__) / "workflows.json").read_text(encoding="utf-8"))
    stages = data.pop("shared_stages")
    data["domains"] = list(data["fallbacks"])
    for flow in data["workflows"]:
        flow["stages"] = [stages[stage] if isinstance(stage, str) else stage for stage in flow["stages"]]
    return data


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _detect(task: str, table: dict[str, list[str]]) -> str | None:
    text = f" {_normalize(task)} "
    for name, phrases in table.items():
        if any(f" {_normalize(phrase)} " in text for phrase in phrases):
            return name
    return None


def _mentions(task: str, phrases: list[str]) -> bool:
    return _detect(task, {"found": phrases}) is not None


def _score(flow: dict, terms: set[str]) -> tuple[bool, int]:
    """A specific operation can take precedence over several incidental subject keywords."""
    count = sum(1 for keyword in flow["keywords"] if (tokens := words(keyword)) and tokens <= terms)
    return bool(count and flow.get("match_first")), count


def _best(domain: str, terms: set[str]) -> tuple[int, dict]:
    flows = (flow for flow in workflows()["workflows"] if flow["domain"] == domain)
    scored = ((_score(flow, terms), flow) for flow in flows)
    score, flow = max(scored, key=lambda item: item[0])
    return score[1], flow


def _scene_subject(task: str) -> str:
    request = _REQUEST_PREFACE.sub("", task.strip())
    request = _SCENE_DEPICTION.sub("", request, count=1)
    return _normalize(_SCENE_DETAILS.split(request, maxsplit=1)[0]).removesuffix(" please")


def _starts_with(task: str, phrases: list[str]) -> bool:
    return any(f"{task} ".startswith(f"{phrase} ") for phrase in phrases)


def _has_scene_subject(subject: str, table: dict[str, list[str]]) -> bool:
    # A place can be the requested subject or qualify an asset, as in "street lamp".
    for head in subject.split(" and "):
        phrase = f" {head}"
        if any(phrase.endswith(f" {asset}") for asset in table["scene_assets"]):
            continue
        if any(phrase.endswith(f" {place}") for place in table["scene_subjects"]):
            return True
    return False


def _choose_domain(task: str, terms: set[str], subject: str) -> str:
    """Resolve the scope of a scene brief before considering production-stage keywords."""
    table = workflows()["domain_words"]
    if _has_scene_subject(subject, table):
        if _starts_with(subject, table["scene_lighting_edits"]):
            return "lighting"
        if _starts_with(subject, table["scene_surface_edits"]):
            return "surfacing"
        if not _starts_with(subject, table["scene_other_edits"]) and not _mentions(subject, table["existing_scene"]):
            return "scene"
    if _mentions(task, table["animation"]):
        return "animation"
    if _mentions(task, table["modeling_verbs"]):
        return "modeling"
    if _mentions(task, table["lighting"]):
        return "lighting"
    if _mentions(task, table["surfacing"]):
        return "surfacing"
    # 'realistic wood' is about a surface, while 'wood cabin' names something to model.
    if _mentions(task, table["material_nouns"]) and _best("modeling", terms)[0] == 0:
        return "surfacing"
    return "modeling"


def workflow_ids() -> list[str]:
    return [flow["id"] for flow in workflows()["workflows"]]


def plans_with_stage(stage: str, task: str | None = None) -> list[str]:
    """IDs of the plans that have a stage, the ones whose keywords the task mentions first."""
    terms = words(task or "")
    flows = [flow for flow in workflows()["workflows"] if any(item["id"] == stage for item in flow["stages"])]
    return [flow["id"] for flow in sorted(flows, key=lambda flow: _score(flow, terms), reverse=True)]


def select_workflow(
    task: str | None,
    style: str | None = None,
    target: str | None = None,
    domain: str | None = None,
    workflow: str | None = None,
) -> dict[str, Any]:
    """Choose a workflow by keyword, or by ID, and filter its stages for the style and target. Deterministic."""
    data = workflows()
    for value, key in ((style, "styles"), (target, "targets"), (domain, "domains")):
        if value is not None and value not in data[key]:
            raise ValueError(f"Unknown {key[:-1]} '{value}'. Choose from: {', '.join(data[key])}")
    task = task or ""
    terms = words(task)
    if workflow is not None:
        flow = next((item for item in data["workflows"] if item["id"] == workflow), None)
        if flow is None:
            raise ValueError(f"Unknown workflow '{workflow}'. Choose from: {', '.join(workflow_ids())}")
        if domain not in (None, flow["domain"]):
            raise ValueError(f"Workflow '{workflow}' is in the {flow['domain']} domain, not {domain}")
        domain = flow["domain"]
        score = int(flow["id"] != data["fallbacks"][domain])
    else:
        subject = _scene_subject(task)
        domain = domain or _choose_domain(task, terms, subject)
        subject_terms = words(subject) if domain in ("modeling", "scene") else terms
        score, flow = _best(domain, subject_terms)
        if score == 0 and subject_terms != terms:
            score, flow = _best(domain, terms)
        if score == 0:
            flow = next(item for item in data["workflows"] if item["id"] == data["fallbacks"][domain])
    subject_style = _detect(_scene_subject(task), data["style_words"]) if domain == "scene" and style is None else None
    style = style or subject_style or _detect(task, data["style_words"]) or flow["default_style"]
    target = target or _detect(task, data["target_words"]) or flow.get("default_target", "render")
    return {
        "domain": domain,
        "workflow": flow["id"],
        "title": flow["title"],
        "summary": flow["summary"],
        "matched": score > 0,
        "style": style,
        "target": target,
        "stages": [
            deepcopy(stage)
            for stage in flow["stages"]
            if style in stage.get("styles", [style]) and target in stage.get("targets", [target])
        ],
    }
