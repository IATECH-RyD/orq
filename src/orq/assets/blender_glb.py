"""Blender (headless): a generated .glb -> an FBX ready for Unity, plus pictures to review it.

Usage: blender --background --factory-startup --python blender_glb.py -- <in.glb> <out.fbx> <name> <height_m|0> [<rebake_px>]

Joins the meshes, puts the origin at the centre of the base, scales to the requested height (generators
give arbitrary sizes; 0 keeps it), triangulates and exports with Unity's conventions (scale 1, -Z forward,
Y up baked into the mesh). Then renders three pictures next to the FBX: two textured views and a wireframe.

With ``rebake_px`` the mesh is rebuilt for an engine: a watertight voxel shell, smoothed, reduced to the
same triangle count, cut into few large UV islands along its sharpest edges, and the colour, the normals
and the occlusion/roughness/metallic of the generated mesh are baked onto it (``<name>_BC``, ``_N`` and
``_ORM`` PNGs next to the FBX). Generated meshes come cut into hundreds of UV islands; this brings a
simple prop to a few dozen.

Prints one JSON line starting with RESULT.
"""

import json
import math
import os
import sys

import bmesh
import bpy
from mathutils import Matrix, Vector

args = sys.argv[sys.argv.index("--") + 1:]
src, dst, name, height = args[0], args[1], args[2], float(args[3])
rebake = int(args[4]) if len(args) > 4 and args[4] not in ("", "0") else 0
#: triangles of the rebuilt mesh (0: as many as the generated one). A retry may give the generator more
#: room, but what reaches the project keeps the budget that was asked for.
budget = int(args[5]) if len(args) > 5 and args[5] not in ("", "0") else 0
#: albedo of the baked colour, linear: at least this mean (0: as generated) and nothing below the floor
albedo_min = float(args[6]) if len(args) > 6 and args[6] not in ("", "0") else 0.0
albedo_floor = float(args[7]) if len(args) > 7 and args[7] not in ("",) else 0.05
UV_ANGLE = float(os.environ.get("ORQ_UV_ANGLE", "89"))
#: drop the faces under a heap that rests on the floor (rubble, a pile of stones)
OPEN_BOTTOM = os.environ.get("ORQ_OPEN_BOTTOM", "") == "1"
#: lowest roughness in the pictures; comfy_job puts the same floor in the delivered MS of a non-metal prop
ROUGH_FLOOR = float(os.environ.get("ORQ_ROUGH_FLOOR", "0.6"))
# Minimum stretch keeps every face visible in one or two charts; angle-based left the drum's end blank.
UV_METHOD = os.environ.get("ORQ_UV_METHOD", "MINIMUM_STRETCH")


def cut_seams(target, sharp_deg: float, back_cut: bool = True) -> None:
    """Mark seams on edges sharper than ``sharp_deg`` and, on every closed piece of the mesh, along the
    shortest path down its back. A rebuilt mesh can come in several pieces (stones of a heap that do not
    touch): each closed one needs its own cut to unfold, or the unwrap squashes it."""
    import heapq
    bm = bmesh.new()
    bm.from_mesh(target.data)
    limit = math.radians(sharp_deg)
    for e in bm.edges:
        e.seam = len(e.link_faces) != 2 or e.calc_face_angle(0.0) > limit
    # pieces: vertices joined by edges
    pieces, seen = [], set()
    for v0 in bm.verts:
        if v0 in seen:
            continue
        piece, stack = [], [v0]
        seen.add(v0)
        while stack:
            v = stack.pop()
            piece.append(v)
            for e in v.link_edges:
                w = e.other_vert(v)
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        pieces.append(piece)
    for piece in pieces:
        closed = all(len(e.link_faces) == 2 for v in piece for e in v.link_edges)
        if not closed and not back_cut:
            continue
        if not closed:
            continue                                  # an open piece already unfolds from its border
        zs = [v.co.z for v in piece]
        lo, hi = min(zs), max(zs)
        span = max(hi - lo, 1e-6)
        back = max(v.co.y for v in piece)

        def pick(z_target):
            return min(piece, key=lambda v: abs(v.co.z - z_target) * 4 + (back - v.co.y))
        start, goal = pick(hi - span * 0.02), pick(lo + span * 0.02)
        if start is goal:
            continue
        # Dijkstra along edges, preferring the back (+Y) side so the cut stays out of view
        dist, prev = {start: 0.0}, {}
        heap = [(0.0, start.index, start)]
        while heap:
            d, _, v = heapq.heappop(heap)
            if v is goal:
                break
            if d > dist.get(v, 1e30):
                continue
            for e in v.link_edges:
                w = e.other_vert(v)
                penalty = 1.0 + 3.0 * max(0.0, (back - (v.co.y + w.co.y) / 2) / span)
                nd = d + e.calc_length() * penalty
                if nd < dist.get(w, 1e30):
                    dist[w], prev[w] = nd, (v, e)
                    heapq.heappush(heap, (nd, w.index, w))
        v = goal
        while v in prev:
            v, e = prev[v]
            e.seam = True
    bm.to_mesh(target.data)
    bm.free()


os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
stem = os.path.splitext(os.path.abspath(dst))[0]


def triangles(obj) -> int:
    return sum(len(p.vertices) - 2 for p in obj.data.polygons)


def uv_islands(obj) -> int:
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv = bm.loops.layers.uv.active
    if uv is None:
        bm.free()
        return 0
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for face in bm.faces:
        keys = [(l.vert.index, round(l[uv].uv.x, 5), round(l[uv].uv.y, 5)) for l in face.loops]
        for k in keys[1:]:
            parent[find(keys[0])] = find(k)
    count = len({find(k) for k in list(parent)})
    bm.free()
    return count


def select_only(obj) -> None:
    bpy.ops.object.mode_set(mode="OBJECT") if bpy.context.object and bpy.context.object.mode != "OBJECT" else None
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


# -- import, join, place ------------------------------------------------------------

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
bpy.ops.object.select_all(action="DESELECT")
for o in meshes:
    o.select_set(True)
bpy.context.view_layer.objects.active = meshes[0]
if len(meshes) > 1:
    bpy.ops.object.join()
obj = bpy.context.view_layer.objects.active
for o in list(bpy.context.scene.objects):
    if o is not obj:
        bpy.data.objects.remove(o, do_unlink=True)
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
low = Vector((min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners)))
high = Vector((max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners)))
size = high - low
factor = height / size.z if height and size.z else 1.0
base = Vector(((low.x + high.x) / 2, (low.y + high.y) / 2, low.z))
obj.data.transform(Matrix.Translation(-base))
obj.data.transform(Matrix.Scale(factor, 4))
obj.location = (0, 0, 0)
select_only(obj)
mod = obj.modifiers.new("tri", "TRIANGULATE")
bpy.ops.object.modifier_apply(modifier=mod.name)
dims = size * factor
diag = dims.length


def remove_needles(target, min_edge: float, min_thinness: float = 60.0) -> int:
    """Delete slivers: long triangles with almost no width (longest edge² / area above ``min_thinness``;
    an even triangle is about 2). Generated meshes sometimes keep one, a spike out of the silhouette."""
    bm = bmesh.new()
    bm.from_mesh(target.data)
    doomed = []
    for f in bm.faces:
        longest = max(e.calc_length() for e in f.edges)
        # Only a sliver that hangs loose (an open edge): the long thin faces of a slender cylinder, a
        # candle stem or an iron bar, share every edge and are surface, not spikes.
        if (longest > min_edge and longest * longest / max(f.calc_area(), 1e-12) > min_thinness
                and any(len(e.link_faces) < 2 for e in f.edges)):
            doomed.append(f)
    bmesh.ops.delete(bm, geom=doomed, context="FACES")
    # Edges and vertices that belong to no face are not surface at all: a stray wire.
    loose_edges = [e for e in bm.edges if not e.link_faces]
    bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
    loose = [v for v in bm.verts if not v.link_faces]
    bmesh.ops.delete(bm, geom=loose, context="VERTS")
    doomed.extend(loose_edges)
    bm.to_mesh(target.data)
    bm.free()
    return len(doomed)


needles = remove_needles(obj, diag * 0.06)
source_tris = triangles(obj)
result = {"source_triangles": source_tris, "source_uv_islands": uv_islands(obj), "needles_removed": needles}
baked = {}

# -- rebuild for the engine and bake ------------------------------------------------------

def rebuild(source, voxel_div: float, smooth_iter: int):
    """A watertight, smoothed copy of ``source`` with as many triangles."""
    target = source.copy()
    target.data = source.data.copy()
    bpy.context.scene.collection.objects.link(target)
    select_only(target)
    target.data.remesh_voxel_size = diag / voxel_div
    bpy.ops.object.voxel_remesh()
    if smooth_iter:
        smooth = target.modifiers.new("smooth", "SMOOTH")
        smooth.factor, smooth.iterations = 0.6, smooth_iter
        bpy.ops.object.modifier_apply(modifier=smooth.name)
    dec = target.modifiers.new("dec", "DECIMATE")
    dec.ratio = min(1.0, (budget or source_tris) / max(1, triangles(target)))
    dec.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=dec.name)
    return target


def lift_albedo(path: str, minimum: float, floor: float) -> dict:
    """Brighten a baked colour map so its mean linear albedo (over the texels in use) reaches ``minimum``
    and nothing falls below ``floor``, with the same soft knee as the textures. Only ever brightens:
    dark wood or bronze came out at 0.01-0.03 and read as black stains in the engine."""
    import numpy as np
    img = bpy.data.images.load(path)
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(-1, 4)
    srgb = px[:, :3]
    lin = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    used = srgb.max(axis=1) > 0.004                     # texels outside every island stay black
    if not used.any():
        return {}
    lum = lin @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    before = float(lum[used].mean())
    gain = 1.0
    for _ in range(5):
        new = np.sqrt((lum[used] * gain) ** 2 + floor ** 2)
        if minimum <= 0:
            break
        gain *= max(1.0, minimum / max(1e-6, float(new.mean())))
    new = np.clip(np.sqrt((lum * gain) ** 2 + floor ** 2), 0, 1)
    ratio = np.where(used, new / np.maximum(lum, 1e-4), 1.0)[:, None]
    lin = np.clip(lin * ratio, 0, 1)
    px[:, :3] = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    img.pixels.foreach_set(px.ravel())
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    bpy.data.images.remove(img)
    after = float((new[used]).mean())
    return {"before": round(before, 3), "after": round(after, 3)}


def uv_squashed(obj) -> float:
    """Share of the surface whose faces got almost no room in the UV layout (under a tenth of the average)."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv = bm.loops.layers.uv.active
    rows = []
    for f in bm.faces:
        area = f.calc_area()
        if area <= 0:
            continue
        pts = [l[uv].uv for l in f.loops]
        uv_area = 0.0
        for i in range(1, len(pts) - 1):
            a, b = pts[i] - pts[0], pts[i + 1] - pts[0]
            uv_area += abs(a.x * b.y - a.y * b.x) / 2
        rows.append((uv_area / area, area))
    bm.free()
    if not rows:
        return 1.0
    total = sum(r[1] for r in rows)
    usual = sum(d * a for d, a in rows) / total          # the layout's average: robust when most is squashed
    return sum(a for d, a in rows if d < usual * 0.1) / total


def silhouettes(obj, grid: int = 160) -> list[set]:
    """Which cells of a front and a side orthographic grid the object covers, by casting rays at it."""
    from mathutils.bvhtree import BVHTree
    tree = BVHTree.FromObject(obj, bpy.context.evaluated_depsgraph_get())
    lo = Vector((-dims.x * 0.6, -dims.y * 0.6, -dims.z * 0.05))
    hi = Vector((dims.x * 0.6, dims.y * 0.6, dims.z * 1.05))
    views = []
    for axis in (1, 0):                                # look along Y (front), then along X (side)
        across = 0 if axis == 1 else 1
        hit = set()
        for i in range(grid):
            for j in range(grid):
                origin = Vector((0.0, 0.0, 0.0))
                origin[across] = lo[across] + (hi[across] - lo[across]) * (i + 0.5) / grid
                origin[2] = lo[2] + (hi[2] - lo[2]) * (j + 0.5) / grid
                origin[axis] = hi[axis] + diag
                direction = Vector((0.0, 0.0, 0.0))
                direction[axis] = -1.0
                if tree.ray_cast(origin, direction)[0] is not None:
                    hit.add((i, j))
        views.append(hit)
    return views


def strays(source_views: list[set], target) -> float:
    """Share of the source's silhouette that the rebuilt mesh no longer covers, worst of two views.
    Thin parts (candle arms, iron scrolls) collapse into lines when the triangles are reduced: distance
    to the surface does not see that, the silhouette does."""
    worst = 0.0
    for before, after in zip(source_views, silhouettes(target)):
        if before:
            worst = max(worst, len(before - after) / len(before))
    return worst


if rebake:
    source = obj
    source.name = name + "_source"
    target, tries = None, []
    source_views = silhouettes(source)
    # Light smoothing first: it keeps the edges of rigid things (a chest, a slab) crisp.
    tries_plan = ((120, 3), (120, 8), (240, 2))
    if os.environ.get("ORQ_VOXEL_DIV"):            # a coarser shell closes the tunnels between piled stones
        tries_plan = ((float(os.environ["ORQ_VOXEL_DIV"]), 4),) + tries_plan
    for voxel_div, smooth_iter in tries_plan:
        candidate = rebuild(source, voxel_div, smooth_iter)
        off = strays(source_views, candidate)
        tries.append(round(off, 4))
        if off <= 0.04:
            target = candidate
            break
        bpy.data.objects.remove(candidate, do_unlink=True)
    result["rebuild_strays"] = tries
    if target is None:
        # Too thin for a voxel rebuild: the generated mesh stays, with its own UV and maps.
        result["rebake_skipped"] = "las partes finas se perdían al rehacer la malla"
        source.name = name
        rebake = 0

if rebake:
    target.name = target.data.name = name
    select_only(target)
    # Seams along the sharpest edges, plus one cut down the back from top to bottom: without it a column
    # unwraps into a ring and the texture smears along it. Few islands, little stretching.
    if OPEN_BOTTOM:
        # A heap on the floor never shows its underside: without it the shell opens like a disk and
        # unwraps in one or two pieces, and the triangles go where they are seen.
        bm = bmesh.new()
        bm.from_mesh(target.data)
        floor_z = min(v.co.z for v in bm.verts) + dims.z * 0.12
        under = [f for f in bm.faces if f.normal.z < -0.15 and f.calc_center_median().z < floor_z]
        bmesh.ops.delete(bm, geom=under, context="FACES")
        bm.to_mesh(target.data)
        bm.free()
        result["bottom_removed"] = len(under)
    cut_seams(target, UV_ANGLE, back_cut=not OPEN_BOTTOM)
    # An unwrap can fail on a hard shape and squash a chart into a strip: then most of the surface gets
    # no texels and the bake comes out black. Check it, and fall back to safer methods.
    for method in (UV_METHOD, "ANGLE_BASED", "SMART"):
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        if method == "SMART":
            bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.004, area_weight=0.0)
        else:
            bpy.ops.uv.unwrap(method=method, margin=0.004)
        # Rotating and fitting the islands' real outline fills more of the texture than their boxes.
        bpy.ops.uv.pack_islands(rotate=True, shape_method="CONCAVE", margin=0.004)
        bpy.ops.object.mode_set(mode="OBJECT")
        squashed = uv_squashed(target)
        result.setdefault("unwrap", []).append([method, round(squashed, 3)])
        if squashed <= 0.15:
            break
    target.data.materials.clear()

    # the generated material, with its occlusion/roughness/metallic image sent to emission for one bake
    src_mat = source.data.materials[0] if source.data.materials else None
    orm_image = None
    if src_mat is not None and src_mat.use_nodes:
        # glTF puts colour into Base Color and the normal map into a Normal Map node; the occlusion/
        # roughness/metallic image goes through a node that splits its channels. It is the other one.
        for node in src_mat.node_tree.nodes:
            if node.type != "TEX_IMAGE" or node.image is None:
                continue
            targets = [l.to_node for l in src_mat.node_tree.links if l.from_node == node]
            to_names = [l.to_socket.name for l in src_mat.node_tree.links if l.from_node == node]
            if "Base Color" in to_names or any(t.type == "NORMAL_MAP" for t in targets):
                continue
            orm_image = node.image

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 4
    # On the processor: ComfyUI still holds its models on the card, and four samples take seconds anyway.
    scene.cycles.device = "CPU"

    def bake(kind: str, image_name: str, colorspace: str, setup=None) -> str:
        img = bpy.data.images.new(image_name, rebake, rebake, alpha=False)
        img.colorspace_settings.name = colorspace
        mat = bpy.data.materials.new(image_name)
        mat.use_nodes = True
        tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
        tex.image = img
        mat.node_tree.nodes.active = tex
        target.data.materials.clear()
        target.data.materials.append(mat)
        restore = setup() if setup else None
        select_only(target)
        source.select_set(True)
        bpy.context.view_layer.objects.active = target
        bake_settings = scene.render.bake
        bake_settings.use_selected_to_active = True
        bake_settings.cage_extrusion = diag * 0.02
        bake_settings.max_ray_distance = diag * 0.06
        bake_settings.margin = 8
        if kind == "DIFFUSE":
            bake_settings.use_pass_direct = False
            bake_settings.use_pass_indirect = False
            bake_settings.use_pass_color = True
        bpy.ops.object.bake(type=kind)
        if restore:
            restore()
        path = f"{stem}_{image_name.split('_')[-1]}.png"
        img.filepath_raw = path
        img.file_format = "PNG"
        img.save()
        return path

    def colour_only():
        # Cycles bakes diffuse colour as base colour × (1 − metallic): a metal would come out black.
        bsdf_nodes = [n for n in src_mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"] if src_mat else []
        saved = []
        for node in bsdf_nodes:
            socket = node.inputs["Metallic"]
            links = [l for l in src_mat.node_tree.links if l.to_socket == socket]
            saved.append((node, socket.default_value, [l.from_socket for l in links]))
            for l in links:
                src_mat.node_tree.links.remove(l)
            socket.default_value = 0.0

        def restore():
            for node, value, froms in saved:
                node.inputs["Metallic"].default_value = value
                for f in froms:
                    src_mat.node_tree.links.new(f, node.inputs["Metallic"])
        return restore

    baked["BC"] = bake("DIFFUSE", f"{name}_BC", "sRGB", colour_only)
    result["albedo"] = lift_albedo(baked["BC"], albedo_min, albedo_floor)
    baked["N"] = bake("NORMAL", f"{name}_N", "Non-Color")
    if orm_image is not None and src_mat is not None:
        def emit_orm():
            nodes, links = src_mat.node_tree.nodes, src_mat.node_tree.links
            tex = nodes.new("ShaderNodeTexImage")
            tex.image = orm_image
            emission = nodes.new("ShaderNodeEmission")
            out = next(n for n in nodes if n.type == "OUTPUT_MATERIAL")
            old = [l for l in links if l.to_node == out and l.to_socket.name == "Surface"]
            old_from = old[0].from_socket if old else None
            links.new(tex.outputs["Color"], emission.inputs["Color"])
            links.new(emission.outputs["Emission"], out.inputs["Surface"])

            def restore():
                if old_from is not None:
                    links.new(old_from, out.inputs["Surface"])
            return restore
        baked["ORM"] = bake("EMIT", f"{name}_ORM", "Non-Color", emit_orm)
    bpy.data.objects.remove(source, do_unlink=True)

    # a plain material with the baked maps, for the pictures
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bc = mat.node_tree.nodes.new("ShaderNodeTexImage")
    bc.image = bpy.data.images.load(baked["BC"])
    mat.node_tree.links.new(bc.outputs["Color"], bsdf.inputs["Base Color"])
    # The pictures must show the delivered finish: the default roughness (0.5) painted a glossy highlight
    # that reviewers took for light baked into the colour.
    bsdf.inputs["Roughness"].default_value = 0.85
    if baked.get("ORM"):
        orm = mat.node_tree.nodes.new("ShaderNodeTexImage")
        orm.image = bpy.data.images.load(baked["ORM"])
        orm.image.colorspace_settings.name = "Non-Color"
        split = mat.node_tree.nodes.new("ShaderNodeSeparateColor")
        mat.node_tree.links.new(orm.outputs["Color"], split.inputs["Color"])
        floor = mat.node_tree.nodes.new("ShaderNodeMath")       # same floor as the delivered MS (see comfy_job)
        floor.operation = "MAXIMUM"
        floor.inputs[1].default_value = ROUGH_FLOOR
        mat.node_tree.links.new(split.outputs["Green"], floor.inputs[0])
        mat.node_tree.links.new(floor.outputs["Value"], bsdf.inputs["Roughness"])
    nm = mat.node_tree.nodes.new("ShaderNodeTexImage")
    nm.image = bpy.data.images.load(baked["N"])
    nm.image.colorspace_settings.name = "Non-Color"
    nmap = mat.node_tree.nodes.new("ShaderNodeNormalMap")
    mat.node_tree.links.new(nm.outputs["Color"], nmap.inputs["Color"])
    mat.node_tree.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
    target.data.materials.clear()
    target.data.materials.append(mat)
    obj = target
    result["baked"] = baked

# -- export -------------------------------------------------------------------------------

select_only(obj)
obj.name = obj.data.name = name
bpy.ops.export_scene.fbx(
    filepath=os.path.abspath(dst), use_selection=True, object_types={"MESH"},
    global_scale=1.0, apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL",
    axis_forward="-Z", axis_up="Y", use_space_transform=True, bake_space_transform=True,
    use_mesh_modifiers=True, mesh_smooth_type="OFF", use_tspace=False, use_triangles=True,
    use_mesh_edges=False, use_custom_props=False, add_leaf_bones=False, bake_anim=False,
    path_mode="STRIP", embed_textures=False)

# -- pictures for whoever reviews it ---------------------------------------------------------------

center = Vector((0, 0, dims.z / 2))
scene = bpy.context.scene
scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x = scene.render.resolution_y = 768
scene.world = bpy.data.worlds.new("w")
scene.world.use_nodes = True
scene.world.node_tree.nodes["Background"].inputs[0].default_value = (0.32, 0.33, 0.36, 1)
scene.world.node_tree.nodes["Background"].inputs[1].default_value = 0.7
sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
sun.data.energy = 3.0
sun.rotation_euler = (math.radians(50), 0, math.radians(30))
scene.collection.objects.link(sun)
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
scene.collection.objects.link(cam)
scene.camera = cam
renders = []


def shoot(angle, path):
    # Fit the largest dimension in the camera's field of view, so tall and long objects stay whole.
    fov = cam.data.angle
    dist = max(dims.x, dims.y, dims.z) * 0.5 / math.tan(fov / 2) * 1.25
    cam.location = center + Vector((math.cos(angle) * dist, math.sin(angle) * dist, dist * 0.25))
    cam.rotation_euler = (center - cam.location).to_track_quat("-Z", "Y").to_euler()
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    renders.append(path)


shoot(math.radians(-60), stem + "_vista_a.png")
shoot(math.radians(120), stem + "_vista_b.png")
scene.render.engine = "BLENDER_WORKBENCH"
wire = obj.modifiers.new("wire", "WIREFRAME")
wire.thickness = max(diag * 0.002, 0.001)
wire.use_replace = False
# Even thickness pushes the wire far out at very sharp angles: a spike in the picture that is not in the mesh.
wire.use_even_offset = False
shoot(math.radians(-60), stem + "_alambre.png")
obj.modifiers.remove(wire)

result.update({"fbx": os.path.abspath(dst), "triangles": triangles(obj), "vertices": len(obj.data.vertices),
               "uv_layers": len(obj.data.uv_layers), "uv_islands": uv_islands(obj),
               "size_m": [round(v, 3) for v in dims], "renders": renders})
print("RESULT " + json.dumps(result))
