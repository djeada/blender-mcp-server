"""Store convex edges and cavities of a mesh as a color attribute for edge-wear and dirt masks.

Args:
    object (str): Mesh object.
    name (str): Attribute name. Default: curvature
    contrast (float): Multiplies the raw curvature before clamping, 0.1 to 50. Default: 4
    smoothing (int): Neighbour-averaging passes, 0 to 20; more gives wider, softer bands. Default: 2

Result:
    name, attribute, vertices, convex (mean and max), concave (mean and max), replaced.

Red holds convexity (outer edges and ridges), green concavity (creases and cavities), blue the
signed value as 0.5 + curvature / 2, and alpha 1. The attribute is per vertex (FLOAT_COLOR,
POINT domain), so detail is limited to the mesh's own vertices: subdivide or bake from a dense
mesh for fine wear. It is computed from the mesh without modifiers and follows the mesh through
later modifiers such as Subdivision. Rerun after editing the shape. Exporters carry it as a vertex
color only when asked to. Up to 500000 vertices; an existing attribute of that name is replaced.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import bpy

MAX_VERTICES = 500000


def curvature(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT":
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    if obj.data.library:
        raise ValueError(f"'{obj.name}' is linked from another file")
    mesh = obj.data
    if not 0 < len(mesh.vertices) <= MAX_VERTICES:
        raise ValueError(f"The mesh must have 1 to {MAX_VERTICES} vertices")
    name = params.get("name") or "curvature"
    if not isinstance(name, str) or len(name) > 63 or name.startswith("."):
        raise ValueError("name must be up to 63 characters and not start with '.'")
    contrast = params.get("contrast", 4.0)
    if isinstance(contrast, bool) or not isinstance(contrast, (int, float)) or not 0.1 <= contrast <= 50:
        raise ValueError("contrast must be between 0.1 and 50")
    passes = params.get("smoothing", 2)
    if isinstance(passes, bool) or not isinstance(passes, int) or not 0 <= passes <= 20:
        raise ValueError("smoothing must be an integer from 0 to 20")
    existing = mesh.attributes.get(name)
    mismatched = existing is not None and (existing.domain != "POINT" or existing.data_type != "FLOAT_COLOR")
    if mismatched and (name in {"position", "normal"} or name.startswith(".")):
        raise ValueError(f"'{name}' is a reserved attribute")

    neighbours = [[] for _ in mesh.vertices]
    for edge in mesh.edges:
        a, b = edge.vertices
        neighbours[a].append(b)
        neighbours[b].append(a)
    positions = [vertex.co.copy() for vertex in mesh.vertices]
    normals = [vertex.normal.copy() for vertex in mesh.vertices]
    values = []
    for index, near in enumerate(neighbours):
        if not near:
            values.append(0.0)
            continue
        total = 0.0
        for other in near:
            offset = positions[other] - positions[index]
            length = offset.length
            if length > 1e-12:
                total += normals[index].dot(offset) / length
        # Neighbours below the tangent plane make a ridge: negative mean, so flip the sign.
        values.append(-total / len(near))
    for _ in range(passes):
        values = [
            (values[i] + sum(values[j] for j in near) / len(near)) / 2 if near else values[i]
            for i, near in enumerate(neighbours)
        ]
    scaled = [max(-1.0, min(1.0, value * contrast)) for value in values]

    replaced = existing is not None
    if existing is not None:
        mesh.attributes.remove(existing)
    attribute = mesh.attributes.new(name, "FLOAT_COLOR", "POINT")
    flat = []
    for value in scaled:
        flat += [max(0.0, value), max(0.0, -value), 0.5 + value / 2, 1.0]
    attribute.data.foreach_set("color", flat)
    mesh.update()
    convex = [max(0.0, v) for v in scaled]
    concave = [max(0.0, -v) for v in scaled]
    return {
        "name": obj.name,
        "attribute": name,
        "vertices": len(scaled),
        "convex": {"mean": round(sum(convex) / len(convex), 4), "max": round(max(convex), 4)},
        "concave": {"mean": round(sum(concave) / len(concave), 4), "max": round(max(concave), 4)},
        "replaced": replaced,
    }


try:
    __result__ = curvature(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
