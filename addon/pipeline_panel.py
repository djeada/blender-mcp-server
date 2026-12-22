"""The Asset Pipeline panel: projects, templates, builds and reviews without an AI client.

It shows what the pipeline service answers and sends requests back; it holds no project state of its own. Everything
is an operator, so each action can be found with F3 and given a shortcut.
"""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any

import bpy

from .pipeline_client import ServiceClient

POLL_SECONDS = 0.25
REFRESH_SECONDS = 3.0
ROWS = 12
ICONS = {
    "succeeded": "CHECKMARK",
    "failed": "ERROR",
    "cancelled": "X",
    "interrupted": "PAUSE",
    "waiting": "QUESTION",
    "running": "PLAY",
    "pending": "SORTTIME",
    "available": "CHECKMARK",
    "current": "CHECKMARK",
    "stale": "FILE_REFRESH",
    "damaged": "ERROR",
    "missing": "GHOST_DISABLED",
}

client = ServiceClient()


class State:
    """What the last answers said. Rebuilt from the service, never written to disk."""

    overview: dict | None = None
    template: dict | None = None
    run: dict | None = None
    asset: dict | None = None
    variants: dict | None = None
    message = ""
    failed = False
    since_refresh = 0.0


state = State()


def _preferences():
    return bpy.context.preferences.addons[__package__].preferences


def _redraw() -> None:
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _say(message: str, failed: bool = False) -> None:
    state.message, state.failed = message[:300], failed


def ask(method: str, params: dict | None = None, then=None, note: str | None = None) -> None:
    """Send a request about the chosen project; `then(result)` runs when it succeeds."""

    def done(result: Any, error: str | None) -> None:
        if error is not None:
            _say(error, True)
        else:
            if note:
                _say(note)
            if then is not None:
                then(result)
        _redraw()

    client.request(method, bpy.path.abspath(bpy.context.window_manager.mcp_pipeline.project), params, done)


def _set(name: str):
    def keep(result: Any) -> None:
        setattr(state, name, result)

    return keep


def _show_run(result: dict) -> None:
    state.run = result


def refresh() -> None:
    ask("overview", None, _set("overview"))
    settings = bpy.context.window_manager.mcp_pipeline
    if state.run is not None:
        ask("status", {"run": state.run["run"]}, _show_run)
    if settings.asset:
        ask("asset", {"action": "representations", "asset": settings.asset}, _set("asset"))


def _tick() -> float | None:
    """Collect answers on the main thread, and refresh while something is building."""
    if not client.running and not client.busy:
        client.collect()
        return None
    if client.collect():
        _redraw()
    state.since_refresh += POLL_SECONDS
    active = state.run is not None and state.run["status"] in ("pending", "running")
    if active and state.since_refresh >= REFRESH_SECONDS and not client.busy:
        state.since_refresh = 0.0
        refresh()
    return POLL_SECONDS


def _items(kind: str) -> list[dict]:
    found: list[dict] = (state.overview or {}).get("definitions", {}).get(kind, [])
    return found


def _asset_changed(settings, _context) -> None:
    state.asset = state.variants = None
    if settings.asset and client.running:
        ask("asset", {"action": "representations", "asset": settings.asset}, _set("asset"))


def _template_changed(settings, _context) -> None:
    state.template = None
    if settings.template and client.running:
        ask("template", {"id": settings.template}, _template_loaded)


def _template_loaded(result: dict) -> None:
    state.template = result
    values = bpy.context.window_manager.mcp_pipeline.values
    values.clear()
    locked = {path.removeprefix("parameters.") for path in result["locked"]}
    for name, spec in result["parameters"].items():
        item = values.add()
        item.name, item.locked = name, name in locked
        item.text = json.dumps(spec.get("default"))
        choices = spec.get("enum")
        low, high = spec.get("minimum"), spec.get("maximum")
        item.hint = (
            f"one of {', '.join(map(str, choices))}"
            if choices
            else f"{low} to {high}"
            if low is not None or high is not None
            else str(spec.get("type", ""))
        )


class MCP_PipelineValue(bpy.types.PropertyGroup):
    text: bpy.props.StringProperty(name="Value")  # type: ignore[valid-type]
    hint: bpy.props.StringProperty()  # type: ignore[valid-type]
    locked: bpy.props.BoolProperty()  # type: ignore[valid-type]


class MCP_PipelineSettings(bpy.types.PropertyGroup):
    project: bpy.props.StringProperty(  # type: ignore[valid-type]
        name="Project", description="Folder of the asset project", subtype="DIR_PATH"
    )
    template: bpy.props.StringProperty(name="Template", update=_template_changed)  # type: ignore[valid-type]
    asset: bpy.props.StringProperty(name="Asset", update=_asset_changed)  # type: ignore[valid-type]
    new_asset: bpy.props.StringProperty(name="New Asset", description="ID of the asset to create")  # type: ignore[valid-type]
    values: bpy.props.CollectionProperty(type=MCP_PipelineValue)  # type: ignore[valid-type]
    notes: bpy.props.StringProperty(name="Notes", description="What was checked")  # type: ignore[valid-type]
    reviewer: bpy.props.StringProperty(name="Reviewer")  # type: ignore[valid-type]


class _Connected:
    """Shared by operators that need the service."""

    @classmethod
    def poll(cls, _context):
        return client.running and state.overview is not None


class MCP_OT_PipelineConnect(bpy.types.Operator):
    """Start the pipeline service and open the chosen project"""

    bl_idname = "mcp.pipeline_connect"
    bl_label = "Open Asset Project"

    create: bpy.props.BoolProperty(name="Create", default=False)  # type: ignore[valid-type]

    def execute(self, context):
        settings = context.window_manager.mcp_pipeline
        if not settings.project:
            self.report({"ERROR"}, "Choose the project folder first")
            return {"CANCELLED"}
        preferences = _preferences()
        environment = {}
        if preferences.pipeline_policy:
            environment["BLENDER_MCP_POLICY_FILE"] = bpy.path.abspath(preferences.pipeline_policy)
        environment.setdefault("BLENDER_BIN", os.environ.get("BLENDER_BIN") or bpy.app.binary_path)
        try:
            client.start(bpy.path.abspath(preferences.server_python), environment)
        except OSError as exc:
            _say(str(exc), True)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        state.overview = state.run = state.asset = state.template = state.variants = None
        _say("Opening the project...")
        method = "init" if self.create else "overview"
        ask(method, {"name": ""}, _set("overview"), "Project open")
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=POLL_SECONDS)
        return {"FINISHED"}


class MCP_OT_PipelineClose(bpy.types.Operator):
    """Stop the pipeline service. Its running builds are interrupted and can be resumed"""

    bl_idname = "mcp.pipeline_close"
    bl_label = "Close Asset Project"

    @classmethod
    def poll(cls, _context):
        return client.running

    def execute(self, _context):
        client.stop()
        state.overview = state.run = state.asset = state.template = state.variants = None
        _say("Closed")
        return {"FINISHED"}


class MCP_OT_PipelineRefresh(_Connected, bpy.types.Operator):
    """Read the project again"""

    bl_idname = "mcp.pipeline_refresh"
    bl_label = "Refresh Asset Project"

    def execute(self, _context):
        refresh()
        return {"FINISHED"}


class MCP_OT_PipelineCreate(_Connected, bpy.types.Operator):
    """Create an asset from the chosen template with these values. The service checks them"""

    bl_idname = "mcp.pipeline_create"
    bl_label = "Create Asset from Template"

    def execute(self, context):
        settings = context.window_manager.mcp_pipeline
        parameters = {}
        for item in settings.values:
            if item.locked:
                continue
            try:
                parameters[item.name] = json.loads(item.text)
            except ValueError:
                parameters[item.name] = item.text  # a bare word is meant as text
            if parameters[item.name] is None:
                del parameters[item.name]
        name = settings.new_asset
        definition = {"template": settings.template, "parameters": parameters}

        def made(_result: Any) -> None:
            settings.asset = name
            refresh()

        ask("create", {"id": name, "data": definition}, made, f"Created {name}")
        return {"FINISHED"}


class MCP_OT_PipelineBuild(_Connected, bpy.types.Operator):
    """Build the chosen asset, or rebuild everything that is out of date"""

    bl_idname = "mcp.pipeline_build"
    bl_label = "Build Asset"

    outdated: bpy.props.BoolProperty(name="Only What Is Out of Date", default=False)  # type: ignore[valid-type]

    def execute(self, context):
        settings = context.window_manager.mcp_pipeline
        if not self.outdated and not settings.asset:
            self.report({"ERROR"}, "Choose an asset first")
            return {"CANCELLED"}

        def started(result: dict) -> None:
            if not result["runs"]:
                _say("Everything is up to date")
                return
            _say(f"Started {len(result['runs'])} build(s)")
            ask("status", {"run": result["runs"][0]["run"]}, _show_run)

        if self.outdated:
            ask("rebuild", {"assets": []}, started)
        else:
            ask("start", {"assets": [settings.asset]}, started)
        return {"FINISHED"}


class MCP_OT_PipelineRun(_Connected, bpy.types.Operator):
    """Show, cancel or resume a build"""

    bl_idname = "mcp.pipeline_run"
    bl_label = "Asset Build"

    run: bpy.props.StringProperty()  # type: ignore[valid-type]
    action: bpy.props.EnumProperty(  # type: ignore[valid-type]
        items=[("status", "Show", ""), ("cancel", "Cancel", ""), ("resume", "Resume", "")]
    )

    def execute(self, _context):
        run = self.run or (state.run or {}).get("run")
        if not run:
            return {"CANCELLED"}
        ask(self.action, {"run": run}, _show_run)
        return {"FINISHED"}


class MCP_OT_PipelineReview(_Connected, bpy.types.Operator):
    """Answer the checkpoint this build waits at"""

    bl_idname = "mcp.pipeline_review"
    bl_label = "Review Asset Checkpoint"

    approved: bpy.props.BoolProperty(default=True)  # type: ignore[valid-type]

    @classmethod
    def poll(cls, _context):
        return client.running and (state.run or {}).get("status") == "waiting"

    def execute(self, context):
        settings = context.window_manager.mcp_pipeline
        if not settings.reviewer.strip() or not settings.notes.strip():
            self.report({"ERROR"}, "Fill in the reviewer and what was checked")
            return {"CANCELLED"}
        data = {
            "approved": self.approved,
            "kind": "human",
            "reviewer": settings.reviewer,
            "notes": settings.notes,
        }
        ask("approve", {"run": (state.run or {}).get("run"), "data": data}, _show_run, "Review recorded")
        settings.notes = ""
        return {"FINISHED"}


class MCP_OT_PipelineVariants(_Connected, bpy.types.Operator):
    """Show the chosen asset's newest set of variants"""

    bl_idname = "mcp.pipeline_variants"
    bl_label = "Show Asset Variants"

    def execute(self, context):
        settings = context.window_manager.mcp_pipeline
        ask("asset", {"action": "variants", "asset": settings.asset}, _set("variants"))
        return {"FINISHED"}


class MCP_OT_PipelineSheet(_Connected, bpy.types.Operator):
    """Render the project's materials and textures into one picture and show it in the image editor"""

    bl_idname = "mcp.pipeline_sheet"
    bl_label = "Preview Resources"

    def execute(self, _context):
        ask("sheet", {}, lambda result: show_image(result["output"]), "Resource sheet ready")
        _say("Rendering the resources...")
        return {"FINISHED"}


class MCP_OT_PipelineOpenImage(_Connected, bpy.types.Operator):
    """Show a published picture in the image editor"""

    bl_idname = "mcp.pipeline_open_image"
    bl_label = "Show Asset Picture"

    path: bpy.props.StringProperty()  # type: ignore[valid-type]

    def execute(self, context):
        root = os.path.realpath(bpy.path.abspath(context.window_manager.mcp_pipeline.project))
        path = os.path.realpath(os.path.join(root, self.path))
        if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
            self.report({"ERROR"}, "That picture is not in the project")
            return {"CANCELLED"}
        show_image(path)
        return {"FINISHED"}


def show_image(path: str) -> None:
    image = bpy.data.images.load(path, check_existing=True)
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "IMAGE_EDITOR":
                area.spaces.active.image = image
                return
    _say(f"Loaded {image.name}; open an Image Editor to see it")


class MCP_PT_Pipeline(bpy.types.Panel):
    bl_label = "Asset Pipeline"
    bl_idname = "MCP_PT_pipeline"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCP"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        settings = context.window_manager.mcp_pipeline
        layout.prop(settings, "project")
        row = layout.row(align=True)
        if client.running:
            row.operator("mcp.pipeline_refresh", text="Refresh", icon="FILE_REFRESH")
            row.operator("mcp.pipeline_close", text="Close", icon="X")
        else:
            row.operator("mcp.pipeline_connect", text="Open", icon="FILE_FOLDER").create = False
            row.operator("mcp.pipeline_connect", text="New", icon="ADD").create = True
        if state.message:
            layout.label(text=state.message, icon="ERROR" if state.failed else "INFO")
        if client.error and not client.running:
            layout.label(text=client.error[:120], icon="ERROR")


class _Section:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCP"
    bl_parent_id = "MCP_PT_pipeline"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, _context):
        return client.running and state.overview is not None


class MCP_PT_PipelineAssets(_Section, bpy.types.Panel):
    bl_label = "Assets"
    bl_idname = "MCP_PT_pipeline_assets"
    bl_options = set()

    def draw(self, context):
        layout = self.layout
        settings = context.window_manager.mcp_pipeline
        for item in _items("asset")[:ROWS]:
            row = layout.row()
            chosen = item["id"] == settings.asset
            row.operator(
                "mcp.pipeline_choose", text=item["id"], icon="RADIOBUT_ON" if chosen else "RADIOBUT_OFF", emboss=chosen
            ).asset = item["id"]
        row = layout.row(align=True)
        row.operator("mcp.pipeline_build", text="Build", icon="PLAY").outdated = False
        row.operator("mcp.pipeline_build", text="Rebuild Outdated", icon="FILE_REFRESH").outdated = True
        if state.asset:
            box = layout.box()
            box.label(text="Representations")
            for item in state.asset["representations"][:ROWS]:
                row = box.row()
                row.label(text=f"{item['representation']}: {item['state']}", icon=ICONS.get(item["state"], "DOT"))
                if str(item.get("path", "")).lower().endswith((".png", ".jpg")):
                    row.operator("mcp.pipeline_open_image", text="", icon="IMAGE_DATA").path = item["path"]
            if not state.asset["representations"]:
                box.label(text="The template gives its outputs no role")
        row = layout.row()
        row.operator("mcp.pipeline_variants", icon="PRESET")
        if state.variants:
            box = layout.box()
            for item in state.variants["variants"][:24]:
                values = ", ".join(f"{key} {value}" for key, value in item["values"].items())
                box.label(text=f"{item['number']}: {values} ({item['verdict']})", icon=ICONS.get(item["status"], "DOT"))


class MCP_PT_PipelineTemplates(_Section, bpy.types.Panel):
    bl_label = "New from Template"
    bl_idname = "MCP_PT_pipeline_templates"

    def draw(self, context):
        layout = self.layout
        settings = context.window_manager.mcp_pipeline
        for item in _items("template")[:ROWS]:
            chosen = item["id"] == settings.template
            layout.operator(
                "mcp.pipeline_choose",
                text=item.get("title", item["id"]),
                icon="RADIOBUT_ON" if chosen else "RADIOBUT_OFF",
                emboss=chosen,
            ).template = item["id"]
        if not state.template:
            return
        box = layout.box()
        for value in settings.values:
            row = box.row()
            row.enabled = not value.locked
            row.prop(value, "text", text=value.name)
            row.label(text="locked" if value.locked else value.hint, icon="LOCKED" if value.locked else "NONE")
        for slot, resource in state.template["resources"].items():
            box.label(text=f"{slot}: {resource or 'from the profile'}", icon="MATERIAL")
        layout.prop(settings, "new_asset")
        layout.operator("mcp.pipeline_create", icon="ADD")


class MCP_PT_PipelineBuilds(_Section, bpy.types.Panel):
    bl_label = "Builds"
    bl_idname = "MCP_PT_pipeline_builds"
    bl_options = set()

    def draw(self, context):
        layout = self.layout
        settings = context.window_manager.mcp_pipeline
        run = state.run
        if run:
            box = layout.box()
            box.label(text=f"{run['asset']}: {run['status']} {run['progress']}", icon=ICONS.get(run["status"], "DOT"))
            if run.get("error"):
                box.label(text=run["error"][:140], icon="ERROR")
            row = box.row(align=True)
            if run["status"] in ("pending", "running", "waiting"):
                row.operator("mcp.pipeline_run", text="Cancel", icon="X").action = "cancel"
            if run["status"] in ("failed", "cancelled", "interrupted"):
                row.operator("mcp.pipeline_run", text="Resume", icon="PLAY").action = "resume"
            if checkpoint := run.get("checkpoint"):
                for line in _wrap(checkpoint["instructions"], 48):
                    box.label(text=line)
                box.prop(settings, "reviewer")
                box.prop(settings, "notes")
                row = box.row(align=True)
                row.operator("mcp.pipeline_review", text="Approve", icon="CHECKMARK").approved = True
                row.operator("mcp.pipeline_review", text="Reject", icon="X").approved = False
        for item in (state.overview or {}).get("recent_runs", [])[:ROWS]:
            button = layout.operator(
                "mcp.pipeline_run",
                text=f"{item['asset']}: {item['status']}",
                icon=ICONS.get(item["status"], "DOT"),
                emboss=False,
            )
            button.run, button.action = item["run"], "status"


class MCP_PT_PipelineResources(_Section, bpy.types.Panel):
    bl_label = "Resources"
    bl_idname = "MCP_PT_pipeline_resources"

    def draw(self, _context):
        layout = self.layout
        for item in _items("resource")[:ROWS]:
            layout.label(text=f"{item['id']} v{item['version']} ({item.get('kind', '')})", icon="MATERIAL")
        layout.operator("mcp.pipeline_sheet", icon="RENDER_STILL")


class MCP_OT_PipelineChoose(_Connected, bpy.types.Operator):
    """Choose an asset or a template"""

    bl_idname = "mcp.pipeline_choose"
    bl_label = "Choose Asset or Template"

    asset: bpy.props.StringProperty()  # type: ignore[valid-type]
    template: bpy.props.StringProperty()  # type: ignore[valid-type]

    def execute(self, context):
        settings = context.window_manager.mcp_pipeline
        if self.asset:
            settings.asset = self.asset
        if self.template:
            settings.template = self.template
        return {"FINISHED"}


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width)[:8]


classes = (
    MCP_PipelineValue,
    MCP_PipelineSettings,
    MCP_OT_PipelineConnect,
    MCP_OT_PipelineClose,
    MCP_OT_PipelineRefresh,
    MCP_OT_PipelineCreate,
    MCP_OT_PipelineBuild,
    MCP_OT_PipelineRun,
    MCP_OT_PipelineReview,
    MCP_OT_PipelineVariants,
    MCP_OT_PipelineSheet,
    MCP_OT_PipelineOpenImage,
    MCP_OT_PipelineChoose,
    MCP_PT_Pipeline,
    MCP_PT_PipelineAssets,
    MCP_PT_PipelineTemplates,
    MCP_PT_PipelineBuilds,
    MCP_PT_PipelineResources,
)


def register() -> None:
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.mcp_pipeline = bpy.props.PointerProperty(type=MCP_PipelineSettings)


def unregister() -> None:
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    client.stop()
    with contextlib.suppress(AttributeError):
        del bpy.types.WindowManager.mcp_pipeline
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
