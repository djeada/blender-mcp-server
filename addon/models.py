"""Small standard-library validators for bridge command parameters.

Blender add-ons run inside Blender's bundled Python, so they cannot assume
third-party packages are installed. These classes intentionally expose the
tiny validation API used by the command handler:
``model_validate(params).model_dump(exclude_none=True)``.
"""

from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

MISSING = object()


def reject_unknown(params: dict, fields) -> None:
    """A misspelled name must not silently run a command with its defaults."""
    unknown = sorted(str(name)[:60] for name in set(params) - set(fields))
    if unknown:
        valid = ", ".join(fields) or "none"
        raise ValueError(f"Unknown parameters: {', '.join(map(repr, unknown[:5]))}. Valid parameters: {valid}")


class BridgeParams:
    fields: dict[str, dict[str, Any]] = {}

    def __init__(self, values: dict[str, Any]):
        self._values = values

    @classmethod
    def model_validate(cls, params: dict | None):
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ValueError(f"{cls.__name__} parameters must be an object")
        reject_unknown(params, cls.fields)

        values: dict[str, Any] = {}
        for name, spec in cls.fields.items():
            value = params.get(name, MISSING)
            if value is MISSING:
                if spec.get("required", False):
                    raise ValueError(f"Missing required parameter: {name}")
                if "default_factory" in spec:
                    value = spec["default_factory"]()
                elif "default" in spec:
                    value = deepcopy(spec["default"])
                else:
                    value = None
            values[name] = cls._validate_field(name, value, spec)

        return cls(values)

    @staticmethod
    def _validate_field(name: str, value: Any, spec: dict[str, Any]) -> Any:
        if value is None:
            if spec.get("allow_none", False):
                return None
            raise ValueError(f"Parameter '{name}' is required")

        expected = spec.get("type")
        if expected == "str" and not isinstance(value, str):
            raise ValueError(f"Parameter '{name}' must be a string")
        if expected == "bool" and not isinstance(value, bool):
            raise ValueError(f"Parameter '{name}' must be a boolean")
        if expected == "list" and not isinstance(value, list):
            raise ValueError(f"Parameter '{name}' must be a list")
        if expected == "dict" and not isinstance(value, dict):
            raise ValueError(f"Parameter '{name}' must be an object")
        if expected == "int" and (not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError(f"Parameter '{name}' must be an integer")
        if expected == "float":
            if not _is_finite_number(value):
                raise ValueError(f"Parameter '{name}' must be a finite number")
            value = float(value)
        if expected == "number_list":
            if not isinstance(value, list):
                raise ValueError(f"Parameter '{name}' must be a list")
            min_length = spec.get("min_length")
            max_length = spec.get("max_length")
            if min_length is not None and len(value) < min_length:
                raise ValueError(f"Parameter '{name}' must have at least {min_length} items")
            if max_length is not None and len(value) > max_length:
                raise ValueError(f"Parameter '{name}' must have at most {max_length} items")
            if not all(_is_finite_number(item) for item in value):
                raise ValueError(f"Parameter '{name}' must contain only finite numbers")
            value = [float(item) for item in value]

        if spec.get("gt") is not None and value <= spec["gt"]:
            raise ValueError(f"Parameter '{name}' must be greater than {spec['gt']}")
        if spec.get("ge") is not None and value < spec["ge"]:
            raise ValueError(f"Parameter '{name}' must be at least {spec['ge']}")
        if spec.get("le") is not None and value > spec["le"]:
            raise ValueError(f"Parameter '{name}' must be at most {spec['le']}")
        return value

    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        if exclude_none:
            return {key: value for key, value in self._values.items() if value is not None}
        return dict(self._values)


def _is_finite_number(value: Any) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False


def field(
    field_type: str,
    default: Any = None,
    *,
    required: bool = False,
    allow_none: bool = False,
    default_factory=None,
    min_length: int | None = None,
    max_length: int | None = None,
    gt: float | int | None = None,
    ge: float | int | None = None,
    le: float | int | None = None,
) -> dict[str, Any]:
    spec = {
        "type": field_type,
        "required": required,
        "allow_none": allow_none,
        "min_length": min_length,
        "max_length": max_length,
        "gt": gt,
        "ge": ge,
        "le": le,
    }
    if default_factory is not None:
        spec["default_factory"] = default_factory
    elif required:
        pass
    else:
        spec["default"] = default
    return spec


class SceneListObjectsParams(BridgeParams):
    fields = {
        "type": field("str", allow_none=True),
        "name": field("str", allow_none=True),
        "collection": field("str", allow_none=True),
        "visible": field("bool", allow_none=True),
        "limit": field("int", allow_none=True, gt=0),
        "offset": field("int", allow_none=True, ge=0),
    }


class PageParams(BridgeParams):
    fields = {
        "limit": field("int", allow_none=True, gt=0),
        "offset": field("int", allow_none=True, ge=0),
    }


class SceneQueryParams(BridgeParams):
    fields = {
        "operation": field("str", required=True),
        "points": field("list", allow_none=True),
        "objects": field("list", allow_none=True),
        "surfaces": field("list", allow_none=True),
        "camera": field("str", allow_none=True),
        "water_level": field("float", allow_none=True),
        "water": field("str", allow_none=True),
        "attributes": field("list", allow_none=True),
        "occlusion": field("bool", False),
        "anchor": field("str", allow_none=True),
        "margin": field("float", 0.0, ge=0),
        "step": field("float", allow_none=True, gt=0),
        "mesh": field("bool", False),
        "resolution": field("list", allow_none=True),
        "resolution_x": field("int", allow_none=True, gt=0, le=65536),
        "resolution_y": field("int", allow_none=True, gt=0, le=65536),
        "denoise": field("bool", allow_none=True),
        "engine": field("str", allow_none=True),
        **PageParams.fields,
    }


class RenderSettingsGetParams(BridgeParams):
    fields = {"groups": field("list", allow_none=True), "ranges": field("bool", False)}


class RenderSettingsSetParams(BridgeParams):
    fields = {"settings": field("dict", required=True)}


class RenderDevicesParams(BridgeParams):
    fields = {"device_type": field("str", allow_none=True), "enable": field("list", allow_none=True)}


class LightLinkGetParams(BridgeParams):
    fields = {"light": field("str", allow_none=True), **PageParams.fields}


class LightLinkSetParams(BridgeParams):
    fields = {
        "operation": field("str", required=True),
        "light": field("str", required=True),
        "receivers": field("list", allow_none=True),
        "blockers": field("list", allow_none=True),
        "replace": field("bool", False),
    }


class DriverListParams(BridgeParams):
    fields = {"name": field("str", allow_none=True), "id_type": field("str", allow_none=True), **PageParams.fields}


class DriverEditParams(BridgeParams):
    fields = {
        "operation": field("str", required=True),
        "id_type": field("str", required=True),
        "name": field("str", required=True),
        "path": field("str", required=True),
        "index": field("int", allow_none=True, ge=0),
        "expression": field("str", allow_none=True),
        "variables": field("list", allow_none=True),
        "replace": field("bool", False),
    }


class ReferenceListParams(BridgeParams):
    fields = {"camera": field("str", allow_none=True)}


class ReferenceSetParams(BridgeParams):
    fields = {
        "operation": field("str", required=True),
        "camera": field("str", allow_none=True),
        "filepath": field("str", allow_none=True),
        "opacity": field("float", 0.5, ge=0, le=1),
        "scale": field("float", 1.0, ge=0.1, le=4),
        "offset": field("number_list", allow_none=True, min_length=2, max_length=2),
        "display": field("str", "FRONT"),
        "frame": field("str", "FIT"),
        "name": field("str", allow_none=True),
        "regions": field("list", allow_none=True),
        "replace": field("bool", False),
    }


class ReferenceCompareParams(BridgeParams):
    fields = {
        "render": field("str", allow_none=True),
        "camera": field("str", allow_none=True),
        "reference": field("str", allow_none=True),
        "regions": field("list", allow_none=True),
        "region_set": field("str", allow_none=True),
        "fit": field("str", "stretch"),
        "resolution": field("int", 512, ge=64, le=1024),
        "samples": field("int", allow_none=True, gt=0),
        "images": field("list", allow_none=True),
        "opacity": field("float", 0.5, ge=0, le=1),
        "image_size": field("int", 512, ge=128, le=1024),
        "draw_regions": field("bool", True),
        "save_directory": field("str", allow_none=True),
        "include_images": field("bool", True),
        "max_bytes": field("int", 4_000_000, ge=10_000, le=5_000_000),
    }


class ObjectGetTransformParams(BridgeParams):
    fields = {"name": field("str", required=True)}


class ObjectGetHierarchyParams(BridgeParams):
    fields = {
        "name": field("str", allow_none=True),
        "max_nodes": field("int", allow_none=True, gt=0),
        "max_depth": field("int", allow_none=True, ge=0),
        "offset": field("int", allow_none=True, ge=0),
    }


class ObjectCreateMeshParams(BridgeParams):
    fields = {
        "type": field("str", "cube"),
        "name": field("str", allow_none=True),
        "location": field("number_list", default_factory=lambda: [0, 0, 0], min_length=3, max_length=3),
        "size": field("float", 2.0, gt=0),
    }


class ObjectDeleteParams(BridgeParams):
    fields = {"name": field("str", required=True)}


class ObjectTranslateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "location": field("number_list", allow_none=True, min_length=3, max_length=3),
        "offset": field("number_list", allow_none=True, min_length=3, max_length=3),
    }


class ObjectRotateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "rotation": field("number_list", default_factory=lambda: [0, 0, 0], min_length=3, max_length=3),
        "degrees": field("bool", True),
    }


class ObjectScaleParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "scale": field("number_list", default_factory=lambda: [1, 1, 1], min_length=3, max_length=3),
    }


class ObjectDuplicateParams(BridgeParams):
    fields = {"name": field("str", required=True), "new_name": field("str", allow_none=True)}


class MaterialCreateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "color": field("number_list", allow_none=True, min_length=3, max_length=4),
    }


class MaterialAssignParams(BridgeParams):
    fields = {"object": field("str", required=True), "material": field("str", required=True)}


class MaterialSetColorParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "color": field("number_list", required=True, min_length=3, max_length=4),
    }


class MaterialSetTextureParams(BridgeParams):
    fields = {"name": field("str", required=True), "filepath": field("str", required=True)}


class RenderStillParams(BridgeParams):
    fields = {
        "output_path": field("str", "//render.png"),
        "resolution_x": field("int", allow_none=True, gt=0),
        "resolution_y": field("int", allow_none=True, gt=0),
        "engine": field("str", allow_none=True),
        "samples": field("int", allow_none=True, gt=0),
        "denoise": field("bool", allow_none=True),
        "device": field("str", allow_none=True),
    }


class RenderAnimationParams(BridgeParams):
    fields = {
        "output_path": field("str", "//render_"),
        "frame_start": field("int", allow_none=True),
        "frame_end": field("int", allow_none=True),
        "engine": field("str", allow_none=True),
        "samples": field("int", allow_none=True, gt=0),
        "denoise": field("bool", allow_none=True),
        "device": field("str", allow_none=True),
    }


class ImportFileParams(BridgeParams):
    fields = {
        "filepath": field("str", required=True),
        "collection": field("str", allow_none=True),
        "names": field("list", allow_none=True),
        "location": field("number_list", allow_none=True, min_length=3, max_length=3),
        "scale": field("float", allow_none=True, gt=0),
    }


class ExportFileParams(BridgeParams):
    fields = {"filepath": field("str", required=True)}


class PythonExecuteParams(BridgeParams):
    fields = {
        "code": field("str", allow_none=True),
        "script_path": field("str", allow_none=True),
        "args": field("dict", allow_none=True),
        "timeout_seconds": field("float", allow_none=True, gt=0),
    }


class JobIdParams(BridgeParams):
    fields = {"job_id": field("str", required=True)}


class CameraCreateParams(BridgeParams):
    fields = {
        "name": field("str", allow_none=True),
        "location": field("number_list", allow_none=True, min_length=3, max_length=3),
        "rotation": field("number_list", allow_none=True, min_length=3, max_length=3),
        "look_at": field("number_list", allow_none=True, min_length=3, max_length=3),
        "projection": field("str", allow_none=True),
        "lens": field("float", allow_none=True, gt=0),
        "ortho_scale": field("float", allow_none=True, gt=0),
        "clip_start": field("float", allow_none=True, gt=0),
        "clip_end": field("float", allow_none=True, gt=0),
        "set_active": field("bool", False),
        "depth_of_field": field("bool", allow_none=True),
        "f_stop": field("float", allow_none=True, gt=0),
        "focus_distance": field("float", allow_none=True, gt=0),
        "focus_object": field("str", allow_none=True),
    }


class CameraUpdateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "location": field("number_list", allow_none=True, min_length=3, max_length=3),
        "rotation": field("number_list", allow_none=True, min_length=3, max_length=3),
        "look_at": field("number_list", allow_none=True, min_length=3, max_length=3),
        "projection": field("str", allow_none=True),
        "lens": field("float", allow_none=True, gt=0),
        "ortho_scale": field("float", allow_none=True, gt=0),
        "clip_start": field("float", allow_none=True, gt=0),
        "clip_end": field("float", allow_none=True, gt=0),
        "set_active": field("bool", False),
        "depth_of_field": field("bool", allow_none=True),
        "f_stop": field("float", allow_none=True, gt=0),
        "focus_distance": field("float", allow_none=True, gt=0),
        "focus_object": field("str", allow_none=True),
    }


class LightCreateParams(BridgeParams):
    fields = {
        "type": field("str", "POINT"),
        "name": field("str", allow_none=True),
        "location": field("number_list", allow_none=True, min_length=3, max_length=3),
        "rotation": field("number_list", allow_none=True, min_length=3, max_length=3),
        "look_at": field("number_list", allow_none=True, min_length=3, max_length=3),
        "color": field("number_list", allow_none=True, min_length=3, max_length=4),
        "energy": field("float", allow_none=True, gt=0),
        "size": field("float", allow_none=True, gt=0),
        "size_y": field("float", allow_none=True, gt=0),
        "angle": field("float", allow_none=True, gt=0),
        "spot_angle": field("float", allow_none=True, gt=0),
        "spot_blend": field("float", allow_none=True),
        "shape": field("str", allow_none=True),
        "temperature": field("float", allow_none=True, gt=0),
    }


class LightUpdateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "type": field("str", allow_none=True),
        "location": field("number_list", allow_none=True, min_length=3, max_length=3),
        "rotation": field("number_list", allow_none=True, min_length=3, max_length=3),
        "look_at": field("number_list", allow_none=True, min_length=3, max_length=3),
        "color": field("number_list", allow_none=True, min_length=3, max_length=4),
        "energy": field("float", allow_none=True, gt=0),
        "size": field("float", allow_none=True, gt=0),
        "size_y": field("float", allow_none=True, gt=0),
        "angle": field("float", allow_none=True, gt=0),
        "spot_angle": field("float", allow_none=True, gt=0),
        "spot_blend": field("float", allow_none=True),
        "shape": field("str", allow_none=True),
        "temperature": field("float", allow_none=True, gt=0),
        "shared_data": field("str", "error"),
    }


class LightingInspectParams(BridgeParams):
    fields = {
        "include_options": field("bool", False),
        **PageParams.fields,
    }


class ColorManagementParams(BridgeParams):
    fields = {
        "display_device": field("str", allow_none=True),
        "view_transform": field("str", allow_none=True),
        "look": field("str", allow_none=True),
        "exposure": field("float", allow_none=True, ge=-32, le=32),
        "gamma": field("float", allow_none=True, ge=0, le=5),
    }


class TimelineSetParams(BridgeParams):
    fields = {
        "frame_current": field("int", allow_none=True),
        "frame_start": field("int", allow_none=True),
        "frame_end": field("int", allow_none=True),
    }


class KeyframeInsertParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "property": field("str", required=True),
        "frame": field("int", required=True),
        "value": field("number_list", allow_none=True, min_length=3, max_length=3),
        "interpolation": field("str", allow_none=True),
    }


class KeyframeListParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "property": field("str", allow_none=True),
        **PageParams.fields,
    }


class KeyframeRemoveParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "property": field("str", required=True),
        "frame": field("int", required=True),
    }


class CollectionCreateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "parent": field("str", allow_none=True),
    }


class CollectionRenameParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "new_name": field("str", required=True),
    }


class CollectionObjectParams(BridgeParams):
    fields = {
        "collection": field("str", required=True),
        "object": field("str", required=True),
    }


class ObjectRenameParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "new_name": field("str", required=True),
    }


class ObjectParentParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "parent": field("str", required=True),
        "keep_transform": field("bool", False),
    }


class ObjectUnparentParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "keep_transform": field("bool", False),
    }


class ProjectSaveParams(BridgeParams):
    fields = {"filepath": field("str", allow_none=True), "overwrite": field("bool", False)}


class ProjectOpenParams(BridgeParams):
    fields = {"filepath": field("str", required=True), "discard_changes": field("bool", False)}


class ProjectRevertParams(BridgeParams):
    fields = {"confirm": field("bool", required=True)}


class BatchParams(BridgeParams):
    fields = {"commands": field("list", required=True), "stop_on_error": field("bool", True)}


class ModifierListParams(BridgeParams):
    fields = {"name": field("str", required=True)}


class ModifierAddParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "modifier_type": field("str", required=True),
        "modifier_name": field("str", allow_none=True),
        "properties": field("dict", default_factory=dict),
    }


class ModifierUpdateParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "modifier_name": field("str", required=True),
        "properties": field("dict", required=True),
    }


class ModifierRemoveParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "modifier_name": field("str", required=True),
    }


class MeshInspectParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "source": field("str", "raw"),
        "check_duplicates": field("bool", False),
        "include_regions": field("bool", False),
        "tolerance": field("float", 1e-5, ge=0, le=1000),
        "max_ids": field("int", 10, ge=0, le=100),
        "element_budget": field("int", 500_000, ge=1, le=2_000_000),
    }


class ViewCaptureParams(BridgeParams):
    fields = {
        "object": field("str", allow_none=True),
        "collection": field("str", allow_none=True),
        "include_children": field("bool", True),
        "views": field("list", default_factory=lambda: ["three_quarter"]),
        "projection": field("str", "orthographic"),
        "mode": field("str", "solid"),
        "lighting": field("str", "rig"),
        "resolution": field("int", 512, ge=64, le=1024),
        "include_images": field("bool", True),
        "save_directory": field("str", allow_none=True),
        "max_bytes": field("int", 4_000_000, ge=10_000, le=5_000_000),
        "statistics": field("bool", False),
        "variants": field("list", allow_none=True),
        "focus": field("dict", allow_none=True),
        "reference": field("dict", allow_none=True),
    }


class WorldSetParams(BridgeParams):
    fields = {
        "mode": field("str", allow_none=True),
        "color": field("number_list", allow_none=True, min_length=3, max_length=3),
        "strength": field("float", allow_none=True, ge=0, le=10_000),
        "filepath": field("str", allow_none=True),
        "rotation": field("float", allow_none=True),
        "sky_type": field("str", allow_none=True),
        "sun_elevation": field("float", allow_none=True),
        "sun_rotation": field("float", allow_none=True),
        "sun_intensity": field("float", allow_none=True),
        "sun_disc": field("bool", allow_none=True),
        "turbidity": field("float", allow_none=True),
        "camera_background": field("number_list", allow_none=True, min_length=3, max_length=3),
        "camera_background_image": field("str", allow_none=True),
        "camera_background_rotation": field("float", allow_none=True, ge=-360, le=360),
        "clear_camera_background": field("bool", False),
        "on_conflict": field("str", "error"),
    }


_SHARED_DATA = field("str", "error")


class MaterialSlotsListParams(BridgeParams):
    fields = {"object": field("str", required=True), **PageParams.fields}


class MaterialSlotAppendParams(BridgeParams):
    fields = {
        "object": field("str", required=True),
        "material": field("str", allow_none=True),
        "link": field("str", "DATA"),
        "shared_data": _SHARED_DATA,
    }


class MaterialSlotReplaceParams(BridgeParams):
    fields = {
        "object": field("str", required=True),
        "index": field("int", required=True, ge=0),
        "material": field("str", allow_none=True),
        "link": field("str", allow_none=True),
        "shared_data": _SHARED_DATA,
    }


class MaterialSlotRemoveParams(BridgeParams):
    fields = {
        "object": field("str", required=True),
        "index": field("int", required=True, ge=0),
        "remap_to": field("int", allow_none=True, ge=0),
        "shared_data": _SHARED_DATA,
    }


class MaterialAssignFacesParams(BridgeParams):
    fields = {
        "object": field("str", required=True),
        "slot": field("int", allow_none=True, ge=0),
        "material": field("str", allow_none=True),
        "face_indices": field("list", allow_none=True),
        "vertex_group": field("str", allow_none=True),
        "from_slot": field("int", allow_none=True, ge=0),
        "match": field("str", "all"),
        "min_weight": field("float", 0.0, ge=0, le=1),
        "shared_data": _SHARED_DATA,
    }


class MaterialTextureSetParams(BridgeParams):
    fields = {
        "name": field("str", required=True),
        "maps": field("dict", allow_none=True),
        "orm": field("str", allow_none=True),
        "uv_map": field("str", allow_none=True),
        "mapping": field("dict", allow_none=True),
        "remove": field("list", allow_none=True),
        "on_conflict": field("str", "error"),
    }


class ShaderGraphInspectParams(BridgeParams):
    fields = {
        "material": field("str", allow_none=True),
        "world": field("bool", False),
        "group_path": field("list", allow_none=True),
        "nodes": field("list", allow_none=True),
        "sockets": field("bool", False),
        **PageParams.fields,
    }


class ShaderGraphEditParams(BridgeParams):
    fields = {
        "material": field("str", allow_none=True),
        "world": field("bool", False),
        "group_path": field("list", allow_none=True),
        "operations": field("list", required=True),
        "shared_data": field("str", "error"),
    }


class MaterialDiagnoseParams(BridgeParams):
    fields = {
        "material": field("str", allow_none=True),
        "object": field("str", allow_none=True),
        "profile": field("str", "gltf"),
        "max_texture_size": field("int", allow_none=True, ge=1, le=65_536),
        "max_texture_memory_mb": field("int", allow_none=True, ge=1, le=1_000_000),
        "alpha_modes": field("list", allow_none=True),
        "allow": field("list", allow_none=True),
        **PageParams.fields,
    }


class MaterialPreviewParams(BridgeParams):
    fields = {
        "material": field("str", required=True),
        "shape": field("str", "sphere"),
        "views": field("list", allow_none=True),
        "resolution": field("int", 384, ge=64, le=1024),
        "include_images": field("bool", True),
        "save_directory": field("str", allow_none=True),
        "max_bytes": field("int", 4_000_000, ge=10_000, le=5_000_000),
    }


class RigLightParams(BridgeParams):
    fields = {
        "azimuth": field("float", required=True, ge=-360, le=360),
        "elevation": field("float", required=True, ge=-90, le=90),
        "distance": field("float", 4.0, ge=0.1, le=100),
        "size": field("float", 1.5, ge=0.01, le=100),
        "ratio": field("float", 1.0, ge=0, le=20),
        "kelvin": field("float", 5600.0),
    }


class LightingRigApplyParams(BridgeParams):
    fields = {
        "rig": field("str", allow_none=True),
        "layout": field("dict", allow_none=True),
        "object": field("str", allow_none=True),
        "collection": field("str", allow_none=True),
        "include_children": field("bool", True),
        "name": field("str", allow_none=True),
        "camera": field("str", allow_none=True),
        "rotation": field("float", 0.0, ge=-360, le=360),
        "exposure_stops": field("float", 0.0, ge=-10, le=10),
        "distance_scale": field("float", 1.0, ge=0.25, le=10),
        "size_scale": field("float", 1.0, ge=0.05, le=10),
        "ratios": field("dict", allow_none=True),
        "temperatures": field("dict", allow_none=True),
        "colors": field("dict", allow_none=True),
        "on_existing": field("str", "error"),
    }


class LightingRigRemoveParams(BridgeParams):
    fields = {"name": field("str", required=True)}


class CameraFrameParams(BridgeParams):
    fields = {
        "camera": field("str", required=True),
        "object": field("str", allow_none=True),
        "collection": field("str", allow_none=True),
        "include_children": field("bool", True),
        "azimuth": field("float", 0.0, ge=-360, le=360),
        "elevation": field("float", 10.0, ge=-90, le=90),
        "projection": field("str", "PERSP"),
        "lens": field("float", 70.0, ge=1, le=5000),
        "margin": field("float", 1.15, ge=1, le=10),
        "aspect": field("float", allow_none=True, ge=0.05, le=20),
        "set_active": field("bool", False),
    }
