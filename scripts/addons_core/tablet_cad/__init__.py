# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Tablet CAD: a FreeCAD-style parametric sketcher for Blender on Android.

The idea is a Part Design workflow that only needs a finger (or a pen):

1. Pick a plane, draw a rectangle, a circle or a closed polygon. The sketch is
   a real object, stored parametrically (centre, width, height, radius), and it
   is displayed as a curve so it stays visible under the body.
2. Pad it into a solid, or use it to cut a pocket out of an existing body.
3. Add chamfers, fillets, shells and booleans.
4. Every feature is a row in the *Feature tree* with editable numbers, and the
   whole body is rebuilt from the feature list, so editing an old dimension
   re-runs the model the way a CAD history tree does.

Everything is plain Python over `bmesh` and boolean modifiers, with no C changes,
so it keeps working across Blender builds.
"""

import json
import math

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector

bl_info = {
    "name": "Tablet CAD",
    "author": "Blender Foundation",
    "version": (2, 0, 0),
    "blender": (5, 0, 0),
    "location": "3D Viewport > Sidebar (N) > CAD, and the on-screen tool rail",
    "description": "Parametric sketching, pads, pockets and a feature tree for touch screens",
    "category": "Modeling",
}

MM = 0.001
CIRCLE_STEPS = 48
SNAP_MM = 1.0

# Plane presets: origin, normal, u axis, v axis. The sketch is drawn in (u, v).
PLANES = {
    "TOP": ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    "FRONT": ((0.0, 0.0, 0.0), (0.0, -1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "RIGHT": ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
}


def plane_from_preset(name):
    origin, normal, u, v = PLANES[name]
    return {"o": list(origin), "n": list(normal), "u": list(u), "v": list(v)}


def plane_from_face(point, normal):
    normal = Vector(normal).normalized()
    up = Vector((0.0, 0.0, 1.0))
    if abs(normal.dot(up)) > 0.95:
        up = Vector((0.0, 1.0, 0.0))
    u = normal.cross(up).normalized()
    v = normal.cross(u).normalized()
    return {"o": list(Vector(point)), "n": list(normal), "u": list(u), "v": list(v)}


def plane_to_world(plane, u, v):
    o = Vector(plane["o"])
    return o + Vector(plane["u"]) * u + Vector(plane["v"]) * v


def world_to_plane(plane, point):
    rel = Vector(point) - Vector(plane["o"])
    return Vector((rel.dot(Vector(plane["u"])), rel.dot(Vector(plane["v"]))))


# ---------------------------------------------------------------------------
# Sketch data
# ---------------------------------------------------------------------------

SKETCH_KEY = "cad_sketch"
STACK_KEY = "cad_stack"


def get_sketch(obj):
    raw = obj.get(SKETCH_KEY)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def set_sketch(obj, data):
    obj[SKETCH_KEY] = json.dumps(data)


def sketch_shapes(sketch):
    return sketch.get("shapes", []) if sketch else []


def shape_loop(shape):
    """2D points of one sketch shape, counter clockwise."""
    kind = shape.get("t", "rect")
    if kind == "circle":
        cx, cy = shape["c"]
        r = float(shape["r"])
        pts = [(cx + r * math.cos(2.0 * math.pi * i / CIRCLE_STEPS),
                cy + r * math.sin(2.0 * math.pi * i / CIRCLE_STEPS))
               for i in range(CIRCLE_STEPS)]
    elif kind == "poly":
        pts = [(float(p[0]), float(p[1])) for p in shape.get("pts", [])]
    else:
        cx, cy = shape["c"]
        w = float(shape["w"]) * 0.5
        h = float(shape["h"]) * 0.5
        pts = [(cx - w, cy - h), (cx + w, cy - h), (cx + w, cy + h), (cx - w, cy + h)]

    if len(pts) >= 3:
        area = 0.0
        for i in range(len(pts)):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % len(pts)]
            area += x0 * y1 - x1 * y0
        if area < 0.0:
            pts.reverse()
    return pts


def update_sketch_display(obj):
    """Refresh the curve that draws a sketch object."""
    sketch = get_sketch(obj)
    data = obj.data
    data.splines.clear()
    if sketch is None:
        return
    plane = sketch["plane"]
    for shape in sketch_shapes(sketch):
        pts = shape_loop(shape)
        if len(pts) < 2:
            continue
        spline = data.splines.new('POLY')
        spline.points.add(len(pts) - 1)
        for i, (u, v) in enumerate(pts):
            world = plane_to_world(plane, u, v)
            spline.points[i].co = (world.x, world.y, world.z, 1.0)
        spline.use_cyclic_u = True


def new_sketch_object(name, plane):
    curve = bpy.data.curves.new(name, type='CURVE')
    curve.dimensions = '3D'
    curve.resolution_u = 4
    obj = bpy.data.objects.new(name, curve)
    bpy.context.collection.objects.link(obj)
    set_sketch(obj, {"plane": plane, "shapes": []})
    return obj


# ---------------------------------------------------------------------------
# Solid building
# ---------------------------------------------------------------------------


def prism_mesh(plane, loops, distance, name="CAD_prism"):
    """Closed prism from 2D loops on a plane, extruded along the plane normal."""
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    normal = Vector(plane["n"])
    for loop in loops:
        if len(loop) < 3:
            continue
        verts = [bm.verts.new(plane_to_world(plane, u, v)) for u, v in loop]
        try:
            face = bm.faces.new(verts)
        except ValueError:
            continue
        ret = bmesh.ops.extrude_face_region(bm, geom=[face])
        moved = [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]
        bmesh.ops.translate(bm, verts=moved, vec=normal * distance)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    return mesh


def _temporary_object(mesh, name="CAD_temp"):
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def _bake(body):
    """Replace the body mesh with the evaluated result of its modifiers."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    depsgraph.update()
    evaluated = body.evaluated_get(depsgraph)
    new_mesh = bpy.data.meshes.new_from_object(evaluated)
    old = body.data
    new_mesh.name = old.name if old else "CAD_body"
    body.data = new_mesh
    if old is not None and old.users == 0:
        bpy.data.meshes.remove(old)


def _boolean(body, other, mode):
    mod = body.modifiers.new("CAD_boolean", 'BOOLEAN')
    mod.operation = mode
    mod.object = other
    mod.solver = 'EXACT'
    _bake(body)
    body.modifiers.remove(mod)


def _mesh_empty(mesh):
    return mesh is None or len(mesh.vertices) == 0


def _assign(body, mesh):
    old = body.data
    body.data = mesh
    if old is not None and old.users == 0 and old != mesh:
        bpy.data.meshes.remove(old)


def _bevel_mesh(body, distance, segments, which):
    mesh = body.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    if not bm.edges:
        bm.free()
        return
    if which == "ALL":
        edges = list(bm.edges)
    else:
        zs = [v.co.z for v in bm.verts]
        if not zs:
            bm.free()
            return
        target = max(zs) if which == "TOP" else min(zs)
        span = max(zs) - min(zs)
        eps = max(span * 0.02, MM * 0.01)
        edges = [e for e in bm.edges
                 if abs(e.verts[0].co.z - target) <= eps and abs(e.verts[1].co.z - target) <= eps]
    if edges:
        try:
            bmesh.ops.bevel(bm,
                            geom=edges,
                            offset=float(distance),
                            segments=max(1, int(segments)),
                            affect='EDGES',
                            profile=0.5,
                            clamp_overlap=True)
        except TypeError:
            bmesh.ops.bevel(bm,
                            geom=edges,
                            offset=float(distance),
                            segments=max(1, int(segments)),
                            profile=0.5)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def _shell_mesh(body, thickness):
    mesh = body.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    if bm.faces:
        bmesh.ops.solidify(bm, geom=list(bm.faces), thickness=-abs(float(thickness)))
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def _sketch_loops(name):
    obj = bpy.data.objects.get(name)
    if obj is None:
        return None, []
    sketch = get_sketch(obj)
    if sketch is None:
        return None, []
    loops = [shape_loop(shape) for shape in sketch_shapes(sketch)]
    return sketch, [loop for loop in loops if len(loop) >= 3]


def rebuild_body(body):
    """Replay the feature stack of a body into its mesh."""
    raw = body.get(STACK_KEY)
    if not raw:
        return
    try:
        features = json.loads(raw)
    except (TypeError, ValueError):
        return

    for index, feature in enumerate(features):
        kind = feature.get("t")
        try:
            if kind in {"pad", "pocket"}:
                sketch, loops = _sketch_loops(feature.get("sketch", ""))
                if sketch is None or not loops:
                    continue
                distance = float(feature.get("dist", 10.0 * MM))
                if feature.get("reverse"):
                    distance = -distance
                mesh = prism_mesh(sketch["plane"], loops, distance)
                temp = _temporary_object(mesh, "CAD_%s_%d" % (kind, index))
                if _mesh_empty(body.data if body.data else None):
                    _assign(body, mesh)
                    bpy.data.objects.remove(temp, do_unlink=True)
                else:
                    _boolean(body, temp, 'UNION' if kind == "pad" else 'DIFFERENCE')
                    bpy.data.objects.remove(temp, do_unlink=True)
                for obj in list(bpy.data.objects):
                    if obj.name.startswith("CAD_%s_" % kind) and obj.name.endswith(str(index)):
                        if obj.name not in {o.name for o in bpy.context.scene.objects}:
                            continue
            elif kind == "chamfer":
                _bevel_mesh(body,
                            float(feature.get("dist", 2.0 * MM)),
                            int(feature.get("segments", 2)),
                            feature.get("edges", "ALL"))
            elif kind == "shell":
                _shell_mesh(body, float(feature.get("thickness", 2.0 * MM)))
            elif kind == "boolean":
                other = bpy.data.objects.get(feature.get("target", ""))
                if other is None or other.type != 'MESH' or other is body:
                    continue
                _boolean(body, other, feature.get("mode", 'UNION'))
        except Exception as ex:  # keep the rest of the tree usable
            print("Tablet CAD: feature %d (%s) failed: %s" % (index, kind, ex))
    body.data.update()


def add_feature(body, feature):
    raw = body.get(STACK_KEY)
    features = json.loads(raw) if raw else []
    features.append(feature)
    body[STACK_KEY] = json.dumps(features)
    rebuild_body(body)


def get_features(body):
    raw = body.get(STACK_KEY) if body else None
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return []


def set_features(body, features):
    body[STACK_KEY] = json.dumps(features)
    rebuild_body(body)


def active_body(context):
    obj = context.active_object
    if obj is not None and obj.type == 'MESH' and obj.get(STACK_KEY):
        return obj
    for obj in context.selected_objects:
        if obj.type == 'MESH' and obj.get(STACK_KEY):
            return obj
    return None


def selected_sketch(context):
    for obj in context.selected_objects:
        if obj.type == 'CURVE' and obj.get(SKETCH_KEY):
            return obj
    if context.active_object is not None and context.active_object.type == 'CURVE' \
            and context.active_object.get(SKETCH_KEY):
        return context.active_object
    return None


# ---------------------------------------------------------------------------
# View helpers
# ---------------------------------------------------------------------------


def view_plane_point(context, event_xy):
    """Intersect the mouse ray with the active sketch plane, or Z=0."""
    region = context.region
    rv3d = context.region_data
    if region is None or rv3d is None:
        return None
    origin, direction = view3d_utils.region_2d_to_ray(
        region, rv3d, Vector(event_xy))
    direction = direction.normalized()
    plane = context.scene.get("cad_active_plane")
    if plane:
        try:
            plane = json.loads(plane)
        except (TypeError, ValueError):
            plane = None
    if not plane:
        plane = plane_from_preset("TOP")
    normal = Vector(plane["n"])
    denom = direction.dot(normal)
    if abs(denom) < 1e-8:
        return plane, Vector((0.0, 0.0))
    t = (Vector(plane["o"]) - origin).dot(normal) / denom
    if t <= 0.0:
        return plane, Vector((0.0, 0.0))
    hit = origin + direction * t
    return plane, world_to_plane(plane, hit)


def snap(value_2d):
    step = SNAP_MM * MM
    return Vector((round(value_2d.x / step) * step, round(value_2d.y / step) * step))


def set_active_plane(plane):
    bpy.context.scene["cad_active_plane"] = json.dumps(plane)


# ---------------------------------------------------------------------------
# Sketch modal operators
# ---------------------------------------------------------------------------


class CAD_OT_sketch_shape(bpy.types.Operator):
    """Draw a sketch shape on a plane with a finger or pen"""

    bl_idname = "cad.sketch_shape"
    bl_label = "Sketch"
    bl_options = {'REGISTER', 'UNDO'}

    shape: EnumProperty(name="Shape",
                        items=(("RECT", "Rectangle", ""),
                               ("CIRCLE", "Circle", ""),
                               ("POLY", "Polygon", "")))
    plane: EnumProperty(name="Plane",
                        items=(("TOP", "Top", ""),
                               ("FRONT", "Front", ""),
                               ("RIGHT", "Right", ""),
                               ("FACE", "Face under cursor", "")))

    def _plane(self, context, event):
        if self.plane == "FACE":
            region = context.region
            rv3d = context.region_data
            origin, direction = view3d_utils.region_2d_to_ray(
                region, rv3d, Vector((event.mouse_region_x, event.mouse_region_y)))
            hit, location, normal, _index = context.scene.ray_cast(
                context.evaluated_depsgraph_get(), origin, direction.normalized())
            if hit:
                return plane_from_face(location, normal)
        return plane_from_preset(self.plane if self.plane != "FACE" else "TOP")

    def _preview(self, context, plane, points, close=False):
        obj = self._preview_obj
        if obj is None:
            curve = bpy.data.curves.new("CAD_preview", 'CURVE')
            curve.dimensions = '3D'
            obj = bpy.data.objects.new("CAD_preview", curve)
            bpy.context.collection.objects.link(obj)
            self._preview_obj = obj
        data = obj.data
        data.splines.clear()
        if len(points) < 2:
            return
        spline = data.splines.new('POLY')
        spline.points.add(len(points) - 1)
        for i, point in enumerate(points):
            world = plane_to_world(plane, point[0], point[1])
            spline.points[i].co = (world.x, world.y, world.z, 1.0)
        spline.use_cyclic_u = close

    def _drop_preview(self):
        obj = self._preview_obj
        self._preview_obj = None
        if obj is not None:
            curve = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if curve.users == 0:
                bpy.data.curves.remove(curve)

    def _finish(self, context):
        plane = self._plane_data
        shapes = []
        if self.shape == "RECT":
            (u0, v0), (u1, v1) = self._start, self._end
            shapes.append({"t": "rect",
                           "c": [(u0 + u1) * 0.5, (v0 + v1) * 0.5],
                           "w": abs(u1 - u0),
                           "h": abs(v1 - v0)})
        elif self.shape == "CIRCLE":
            centre = self._start
            radius = (self._end - self._start).length
            shapes.append({"t": "circle", "c": [centre.x, centre.y], "r": radius})
        else:
            shapes.append({"t": "poly", "pts": [[p.x, p.y] for p in self._points]})

        sketch = new_sketch_object("Sketch", plane)
        data = get_sketch(sketch)
        data["shapes"] = shapes
        set_sketch(sketch, data)
        update_sketch_display(sketch)

        for obj in context.selected_objects:
            obj.select_set(False)
        sketch.select_set(True)
        context.view_layer.objects.active = sketch
        self._drop_preview()
        return {'FINISHED'}

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'}:
            self._drop_preview()
            return {'CANCELLED'}

        plane = self._plane_data
        if event.type == 'MOUSEMOVE':
            result = view_plane_point(context, (event.mouse_region_x, event.mouse_region_y))
            if result is None:
                return {'RUNNING_MODAL'}
            _plane, point = result
            point = snap(point)
            if self.shape == "POLY":
                points = list(self._points) + [point] if self._points else [point]
                self._preview(context, plane, points, False)
            elif self._start is not None:
                self._end = point
                self._preview(context, plane, self._preview_points(), True)
            else:
                self._preview(context, plane, [(point.x, point.y)], False)
            if context.area is not None:
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            result = view_plane_point(context, (event.mouse_region_x, event.mouse_region_y))
            if result is None:
                return {'RUNNING_MODAL'}
            _plane, point = result
            point = snap(point)

            if self.shape == "POLY":
                if len(self._points) >= 3 and (point - self._points[0]).length <= 5.0 * MM:
                    self._end = point
                    return self._finish(context)
                self._points.append(point)
                return {'RUNNING_MODAL'}

            if self._start is None:
                self._start = point
                return {'RUNNING_MODAL'}
            self._end = point
            if (self._end - self._start).length < 0.5 * MM:
                self._start = None
                return {'RUNNING_MODAL'}
            return self._finish(context)

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self.shape == "POLY":
                return {'RUNNING_MODAL'}
            if self._start is None:
                return {'RUNNING_MODAL'}
            result = view_plane_point(context, (event.mouse_region_x, event.mouse_region_y))
            if result is None:
                return {'RUNNING_MODAL'}
            _plane, point = result
            self._end = snap(point)
            if (self._end - self._start).length < 0.5 * MM:
                return {'RUNNING_MODAL'}
            return self._finish(context)

        if event.type in {'RET', 'NUMPAD_ENTER'} and self.shape == "POLY":
            if len(self._points) >= 3:
                self._end = self._points[-1]
                return self._finish(context)
            self._drop_preview()
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def _preview_points(self):
        u0, v0 = self._start
        u1, v1 = self._end if self._end is not None else self._start
        if self.shape == "RECT":
            return [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
        radius = (Vector((u1, v1)) - Vector((u0, v0))).length
        return [(u0 + radius * math.cos(2.0 * math.pi * i / 32),
                 v0 + radius * math.sin(2.0 * math.pi * i / 32)) for i in range(32)]

    def invoke(self, context, event):
        self._preview_obj = None
        self._points = []
        self._start = None
        self._end = None
        self._plane_data = self._plane(context, event)
        set_active_plane(self._plane_data)
        context.window_manager.modal_handler_add(self)
        if context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, "Draw: tap and drag to define the shape")
        return {'RUNNING_MODAL'}


# ---------------------------------------------------------------------------
# Feature operators
# ---------------------------------------------------------------------------


class CAD_OT_pad(bpy.types.Operator):
    """Turn the selected sketch into a new body (pad)"""

    bl_idname = "cad.pad"
    bl_label = "Pad"
    bl_options = {'REGISTER', 'UNDO'}

    dist: FloatProperty(name="Distance", default=10.0 * MM, subtype='DISTANCE', unit='LENGTH')
    reverse: BoolProperty(name="Reverse", default=False)

    def execute(self, context):
        sketch = selected_sketch(context)
        if sketch is None:
            self.report({'WARNING'}, "Select a sketch first")
            return {'CANCELLED'}
        name = "Body"
        suffix = 1
        while name in bpy.data.objects:
            suffix += 1
            name = "Body.%03d" % suffix
        mesh = bpy.data.meshes.new(name)
        body = bpy.data.objects.new(name, mesh)
        bpy.context.collection.objects.link(body)
        body[STACK_KEY] = json.dumps([{"t": "pad",
                                       "sketch": sketch.name,
                                       "dist": self.dist,
                                       "reverse": self.reverse}])
        rebuild_body(body)
        sketch.hide_set(True)
        for obj in context.selected_objects:
            obj.select_set(False)
        body.select_set(True)
        context.view_layer.objects.active = body
        return {'FINISHED'}


class CAD_OT_pocket(bpy.types.Operator):
    """Cut the selected sketch out of the active body"""

    bl_idname = "cad.pocket"
    bl_label = "Pocket"
    bl_options = {'REGISTER', 'UNDO'}

    dist: FloatProperty(name="Distance", default=5.0 * MM, subtype='DISTANCE', unit='LENGTH')
    reverse: BoolProperty(name="Reverse", default=False)

    def execute(self, context):
        body = active_body(context)
        sketch = selected_sketch(context)
        if body is None:
            self.report({'WARNING'}, "Select a body first")
            return {'CANCELLED'}
        if sketch is None:
            self.report({'WARNING'}, "Select a sketch to cut with")
            return {'CANCELLED'}
        add_feature(body, {"t": "pocket",
                           "sketch": sketch.name,
                           "dist": self.dist,
                           "reverse": self.reverse})
        return {'FINISHED'}


class CAD_OT_feature(bpy.types.Operator):
    """Add a finishing feature to the active body"""

    bl_idname = "cad.feature"
    bl_label = "Add Feature"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(name="Kind",
                       items=(("chamfer", "Chamfer", ""),
                              ("shell", "Shell", "")))
    dist: FloatProperty(name="Distance", default=2.0 * MM, subtype='DISTANCE', unit='LENGTH')
    segments: IntProperty(name="Segments", default=2, min=1, max=64)
    edges: EnumProperty(name="Edges",
                        items=(("ALL", "All edges", ""),
                               ("TOP", "Top edges", ""),
                               ("BOTTOM", "Bottom edges", "")))

    def execute(self, context):
        body = active_body(context)
        if body is None:
            self.report({'WARNING'}, "Select a body first")
            return {'CANCELLED'}
        if self.kind == "chamfer":
            add_feature(body, {"t": "chamfer",
                               "dist": self.dist,
                               "segments": self.segments,
                               "edges": self.edges})
        else:
            add_feature(body, {"t": "shell", "thickness": self.dist})
        return {'FINISHED'}


class CAD_OT_boolean(bpy.types.Operator):
    """Combine the active body with the other selected bodies"""

    bl_idname = "cad.boolean"
    bl_label = "Boolean"
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(name="Mode",
                       items=(("UNION", "Union", ""),
                              ("DIFFERENCE", "Difference", ""),
                              ("INTERSECT", "Intersect", "")))

    def execute(self, context):
        body = active_body(context)
        others = [o for o in context.selected_objects
                  if o is not body and o.type == 'MESH']
        if body is None or not others:
            self.report({'WARNING'}, "Select the body and at least one other body")
            return {'CANCELLED'}
        for other in others:
            add_feature(body, {"t": "boolean", "target": other.name, "mode": self.mode})
            other.hide_set(True)
        return {'FINISHED'}


class CAD_OT_feature_set(bpy.types.Operator):
    """Change a numeric parameter of a feature and rebuild the body"""

    bl_idname = "cad.feature_set"
    bl_label = "Edit Feature"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(name="Index", default=0)
    key: EnumProperty(name="Key",
                      items=(("dist", "Distance", ""),
                             ("thickness", "Thickness", ""),
                             ("segments", "Segments", "")))
    value: FloatProperty(name="Value", default=0.0)
    relative: FloatProperty(name="Step", default=0.0)

    def execute(self, context):
        body = active_body(context)
        if body is None:
            return {'CANCELLED'}
        features = get_features(body)
        if not (0 <= self.index < len(features)):
            return {'CANCELLED'}
        feature = features[self.index]
        current = float(feature.get(self.key, 0.0))
        new_value = self.value + self.relative if self.value else current + self.relative
        if self.key == "segments":
            new_value = max(1, int(round(new_value)))
        feature[self.key] = new_value
        set_features(body, features)
        return {'FINISHED'}


class CAD_OT_feature_edit_value(bpy.types.Operator):
    """Set an absolute value for a feature parameter through a dialog"""

    bl_idname = "cad.feature_edit_value"
    bl_label = "Edit Value"

    index: IntProperty(name="Index", default=0)
    key: EnumProperty(name="Key", items=(("dist", "Distance", ""),
                                         ("thickness", "Thickness", ""),
                                         ("segments", "Segments", "")))
    value: FloatProperty(name="Value", default=0.0, subtype='DISTANCE', unit='LENGTH')

    def invoke(self, context, event):
        body = active_body(context)
        if body is None:
            return {'CANCELLED'}
        features = get_features(body)
        if 0 <= self.index < len(features):
            self.value = float(features[self.index].get(self.key, 0.0))
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "value", text="Value")

    def execute(self, context):
        body = active_body(context)
        if body is None:
            return {'CANCELLED'}
        features = get_features(body)
        if not (0 <= self.index < len(features)):
            return {'CANCELLED'}
        features[self.index][self.key] = self.value
        set_features(body, features)
        return {'FINISHED'}


class CAD_OT_feature_delete(bpy.types.Operator):
    """Remove a feature and rebuild the body"""

    bl_idname = "cad.feature_delete"
    bl_label = "Delete Feature"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(name="Index", default=0)

    def execute(self, context):
        body = active_body(context)
        if body is None:
            return {'CANCELLED'}
        features = get_features(body)
        if not (0 <= self.index < len(features)):
            return {'CANCELLED'}
        features.pop(self.index)
        set_features(body, features)
        return {'FINISHED'}


class CAD_OT_new_part(bpy.types.Operator):
    """Start a new empty part: clear the scene and go back to the top view"""

    bl_idname = "cad.new_part"
    bl_label = "New Part"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        for collection in list(bpy.data.collections):
            if collection.users == 0:
                bpy.data.collections.remove(collection)
        try:
            context.scene["cad_active_plane"] = ""
        except Exception:
            pass
        _apply_scene_units(context.scene)
        screen = getattr(context, "screen", None)
        if screen is not None:
            for area in screen.areas:
                if area.type == 'VIEW_3D':
                    _setup_view3d(area.spaces.active)
        return {'FINISHED'}


class CAD_OT_export(bpy.types.Operator):
    """Write the selected bodies out to a mesh file"""

    bl_idname = "cad.export"
    bl_label = "Export"
    bl_options = {'REGISTER'}

    fmt: EnumProperty(name="Format",
                      items=(("STL", "STL", "Mesh for slicers and other CAD tools"),
                             ("OBJ", "OBJ", "Wavefront mesh"),
                             ("PLY", "PLY", "Polygon mesh")))

    def execute(self, context):
        handler = {"STL": "stl_export", "OBJ": "obj_export", "PLY": "ply_export"}[self.fmt]
        op = getattr(bpy.ops.wm, handler, None)
        if op is None:
            self.report({'ERROR'}, "This build has no %s exporter" % self.fmt)
            return {'CANCELLED'}
        args = {"export_selected_objects": True} if self.fmt in {"STL", "OBJ", "PLY"} else {}
        try:
            op('INVOKE_DEFAULT', **args)
        except Exception as ex:
            self.report({'ERROR'}, "Export failed: %s" % ex)
            return {'CANCELLED'}
        return {'FINISHED'}


class CAD_OT_import(bpy.types.Operator):
    """Bring a mesh in from another CAD or printing tool"""

    bl_idname = "cad.import_mesh"
    bl_label = "Import"
    bl_options = {'REGISTER', 'UNDO'}

    fmt: EnumProperty(name="Format",
                      items=(("STL", "STL", ""), ("OBJ", "OBJ", ""), ("PLY", "PLY", "")))

    def execute(self, context):
        handler = {"STL": "stl_import", "OBJ": "obj_import", "PLY": "ply_import"}[self.fmt]
        op = getattr(bpy.ops.wm, handler, None)
        if op is None:
            self.report({'ERROR'}, "This build has no %s importer" % self.fmt)
            return {'CANCELLED'}
        try:
            op('INVOKE_DEFAULT')
        except Exception as ex:
            self.report({'ERROR'}, "Import failed: %s" % ex)
            return {'CANCELLED'}
        return {'FINISHED'}


class CAD_OT_rebuild(bpy.types.Operator):
    """Rebuild the active body from its feature tree"""

    bl_idname = "cad.rebuild"
    bl_label = "Rebuild"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        body = active_body(context)
        if body is None:
            self.report({'WARNING'}, "Select a body")
            return {'CANCELLED'}
        rebuild_body(body)
        return {'FINISHED'}


class CAD_OT_sketch_set(bpy.types.Operator):
    """Change a sketch dimension and rebuild the bodies that use it"""

    bl_idname = "cad.sketch_set"
    bl_label = "Edit Sketch"
    bl_options = {'REGISTER', 'UNDO'}

    shape_index: IntProperty(name="Shape", default=0)
    key: EnumProperty(name="Key",
                      items=(("w", "Width", ""),
                             ("h", "Height", ""),
                             ("r", "Radius", "")))
    value: FloatProperty(name="Value", default=0.0)
    relative: FloatProperty(name="Step", default=0.0)

    def execute(self, context):
        obj = selected_sketch(context)
        if obj is None:
            return {'CANCELLED'}
        sketch = get_sketch(obj)
        shapes = sketch_shapes(sketch)
        if not (0 <= self.shape_index < len(shapes)):
            return {'CANCELLED'}
        shape = shapes[self.shape_index]
        current = float(shape.get(self.key, 0.0))
        shape[self.key] = max(MM * 0.1, self.value + self.relative if self.value else current + self.relative)
        set_sketch(obj, sketch)
        update_sketch_display(obj)
        for other in bpy.data.objects:
            if other.type == 'MESH' and other.get(STACK_KEY):
                for feature in get_features(other):
                    if feature.get("sketch") == obj.name:
                        rebuild_body(other)
                        break
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# View operators
# ---------------------------------------------------------------------------


class CAD_OT_view(bpy.types.Operator):
    """Switch to a standard orthographic view"""

    bl_idname = "cad.view"
    bl_label = "Standard View"

    view: EnumProperty(name="View",
                       items=(("TOP", "Top", ""),
                              ("FRONT", "Front", ""),
                              ("RIGHT", "Right", ""),
                              ("USER", "3D", ""),
                              ("FRAME", "Frame All", "")))

    def execute(self, context):
        if self.view == "FRAME":
            for area in context.screen.areas:
                if area.type == 'VIEW_3D':
                    with context.temp_override(area=area):
                        bpy.ops.view3d.view_all(center=False)
            return {'FINISHED'}
        rv3d = context.region_data
        if rv3d is None:
            return {'CANCELLED'}
        rv3d.view_perspective = 'ORTHO'
        if self.view == "TOP":
            rv3d.view_rotation = (1.0, 0.0, 0.0, 0.0)
        elif self.view == "FRONT":
            rv3d.view_rotation = Matrix.Rotation(math.radians(90.0), 4, 'X').to_quaternion()
        elif self.view == "RIGHT":
            rv3d.view_rotation = Matrix.Rotation(math.radians(90.0), 4, 'Z').to_quaternion()
        else:
            rv3d.view_perspective = 'PERSP'
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# On-screen tool rail
# ---------------------------------------------------------------------------

RAIL_WIDTH = 84
RAIL_MARGIN = 10
BUTTON_HEIGHT = 56
BUTTON_GAP = 8

RAIL_ITEMS = (
    ("rect", "Rect"),
    ("circle", "Circ"),
    ("poly", "Poly"),
    ("pad", "Pad"),
    ("pocket", "Cut"),
    ("chamfer", "Cham"),
    ("shell", "Shell"),
    ("boolean", "Bool"),
    ("move", "Move"),
    ("measure", "Meas"),
    ("frame", "Fit"),
    ("panel", "N"),
)


def _rail_rects(region_height):
    rects = []
    y = region_height - RAIL_MARGIN - BUTTON_HEIGHT
    for key, label in RAIL_ITEMS:
        rects.append((key, label, RAIL_MARGIN, y, RAIL_WIDTH, BUTTON_HEIGHT))
        y -= BUTTON_HEIGHT + BUTTON_GAP
    return rects


class CAD_OT_rail(bpy.types.Operator):
    """Show the touch tool rail over the viewport"""

    bl_idname = "cad.rail"
    bl_label = "Tool Rail"
    bl_options = {'REGISTER'}

    _handle = None
    _active_rect = None

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def _draw(self, context):
        region = context.region
        if region is None:
            return
        import blf
        import gpu
        from gpu_extras.batch import batch_for_shader

        height = region.height
        rects = _rail_rects(height)
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        indices = ((0, 1, 2), (0, 2, 3))

        prev_blend = gpu.state.blend_get()
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE')

        bg = [(RAIL_MARGIN - 6, RAIL_MARGIN - 6),
              (RAIL_MARGIN + RAIL_WIDTH + 6, RAIL_MARGIN - 6),
              (RAIL_MARGIN + RAIL_WIDTH + 6, height - RAIL_MARGIN + 6),
              (RAIL_MARGIN - 6, height - RAIL_MARGIN + 6)]
        batch = batch_for_shader(shader, 'TRIS', {"pos": bg}, indices=indices)
        shader.bind()
        shader.uniform_float("color", (0.06, 0.06, 0.07, 0.88))
        batch.draw(shader)

        for key, label, x, y, bw, bh in rects:
            hovered = self._active_rect == key
            color = (0.20, 0.52, 0.86, 0.96) if hovered else (0.15, 0.16, 0.19, 0.96)
            quad = ((x, y), (x + bw, y), (x + bw, y + bh), (x, y + bh))
            batch = batch_for_shader(shader, 'TRIS', {"pos": quad}, indices=indices)
            shader.bind()
            shader.uniform_float("color", color)
            batch.draw(shader)

            font_id = 0
            blf.size(font_id, 18)
            text_w, text_h = blf.dimensions(font_id, label)
            blf.color(font_id, 0.95, 0.95, 0.95, 1.0)
            blf.position(font_id, x + (bw - text_w) * 0.5, y + (bh - text_h) * 0.5, 0.0)
            blf.draw(font_id, label)

        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.blend_set(prev_blend)

    def _hit(self, region, x, y):
        for key, _label, bx, by, bw, bh in _rail_rects(region.height):
            if bx <= x <= bx + bw and by <= y <= by + bh:
                return key
        return None

    def _run(self, context, key):
        space = context.space_data
        if key == "rect":
            bpy.ops.cad.sketch_shape(shape='RECT', plane='TOP')
        elif key == "circle":
            bpy.ops.cad.sketch_shape(shape='CIRCLE', plane='TOP')
        elif key == "poly":
            bpy.ops.cad.sketch_shape(shape='POLY', plane='TOP')
        elif key == "pad":
            bpy.ops.cad.pad()
        elif key == "pocket":
            bpy.ops.cad.pocket()
        elif key == "chamfer":
            bpy.ops.cad.feature(kind='chamfer')
        elif key == "shell":
            bpy.ops.cad.feature(kind='shell')
        elif key == "boolean":
            bpy.ops.cad.boolean(mode='UNION')
        elif key == "move":
            with context.temp_override(area=context.area):
                bpy.ops.wm.tool_set_by_id(name="builtin.move")
        elif key == "measure":
            with context.temp_override(area=context.area):
                bpy.ops.wm.tool_set_by_id(name="builtin.measure")
        elif key == "frame":
            bpy.ops.cad.view(view='FRAME')
        elif key == "panel":
            if space is not None:
                space.show_region_ui = not space.show_region_ui

    def modal(self, context, event):
        if event.type == 'ESC':
            self._finish(context)
            return {'CANCELLED'}
        if context.region is None:
            self._finish(context)
            return {'CANCELLED'}
        if event.type == 'MOUSEMOVE':
            self._active_rect = self._hit(context.region, event.mouse_region_x, event.mouse_region_y)
            if context.area is not None:
                context.area.tag_redraw()
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            key = self._hit(context.region, event.mouse_region_x, event.mouse_region_y)
            if key is not None:
                self._run(context, key)
                if context.area is not None:
                    context.area.tag_redraw()
                return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}

    def _finish(self, context):
        if CAD_OT_rail._handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(CAD_OT_rail._handle, 'WINDOW')
            CAD_OT_rail._handle = None
        CAD_OT_rail._active_rect = None
        if context.area is not None:
            context.area.tag_redraw()

    def invoke(self, context, event):
        if CAD_OT_rail._handle is not None:
            self._finish(context)
            self.report({'INFO'}, "Tool rail hidden")
            return {'FINISHED'}
        CAD_OT_rail._handle = bpy.types.SpaceView3D.draw_handler_add(
            self._draw, (context,), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


# ---------------------------------------------------------------------------
# Dimension overlay
# ---------------------------------------------------------------------------


def dimension_lines(context):
    """Everything worth labelling as (world point, text)."""
    lines = []
    sketch = selected_sketch(context)
    if sketch is not None:
        data = get_sketch(sketch)
        if data:
            plane = data["plane"]
            for shape in sketch_shapes(data):
                kind = shape.get("t")
                centre = shape.get("c", (0.0, 0.0))
                point = Vector(plane_to_world(plane, centre[0], centre[1]))
                if kind == "rect":
                    lines.append((point, "%s x %s" % (_mm(shape.get("w", 0.0)),
                                                      _mm(shape.get("h", 0.0)))))
                elif kind == "circle":
                    lines.append((point, "R %s" % _mm(shape.get("r", 0.0))))
                elif kind == "poly":
                    lines.append((point, "%d pt" % len(shape.get("pts", ()))))

    body = active_body(context)
    if body is not None:
        corners = [body.matrix_world @ Vector(corner) for corner in body.bound_box]
        centre = sum(corners, Vector((0.0, 0.0, 0.0))) / 8.0
        size = body.dimensions
        lines.append((centre, "%s x %s x %s" % (_mm(size.x), _mm(size.y), _mm(size.z))))
    return lines


def _draw_dimensions():
    """POST_PIXEL draw handler: dimension labels over the model."""
    context = bpy.context
    region = context.region
    space = context.space_data
    rv3d = context.region_data
    if region is None or rv3d is None or space is None:
        return
    if space.type != 'VIEW_3D':
        return
    try:
        lines = dimension_lines(context)
    except Exception:
        return
    if not lines:
        return

    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader

    try:
        scale = max(1.0, float(context.preferences.view.ui_scale))
    except Exception:
        scale = 1.0
    font_size = int(19 * scale)

    prev_blend = gpu.state.blend_get()
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    indices = ((0, 1, 2), (0, 2, 3))

    for point, text in lines:
        projected = view3d_utils.location_3d_to_region_2d(region, rv3d, point)
        if projected is None:
            continue
        x, y = projected
        if not (0 <= x <= region.width and 0 <= y <= region.height):
            continue
        blf.size(0, font_size)
        width, height = blf.dimensions(0, text)
        pad = 5
        x -= width * 0.5
        if x < 0:
            x = 0
        if x + width > region.width:
            x = region.width - width
        quad = ((x - pad, y - pad), (x + width + pad, y - pad),
                (x + width + pad, y + height + pad), (x - pad, y + height + pad))
        try:
            batch = batch_for_shader(shader, 'TRIS', {"pos": quad}, indices=indices)
            shader.bind()
            shader.uniform_float("color", (0.08, 0.09, 0.11, 0.82))
            batch.draw(shader)
        except Exception:
            pass
        blf.color(0, 0.98, 0.86, 0.35, 1.0)
        blf.position(0, x, y, 0.0)
        blf.draw(0, text)

    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.blend_set(prev_blend)


class CAD_OT_dimensions(bpy.types.Operator):
    """Show or hide dimension labels for the selection"""

    bl_idname = "cad.dimensions"
    bl_label = "Dimension Labels"
    bl_options = {'REGISTER'}

    _handle = None

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def execute(self, context):
        cls = CAD_OT_dimensions
        if cls._handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(cls._handle, 'WINDOW')
            cls._handle = None
            self.report({'INFO'}, "Dimension labels off")
        else:
            cls._handle = bpy.types.SpaceView3D.draw_handler_add(
                _draw_dimensions, (), 'WINDOW', 'POST_PIXEL')
            self.report({'INFO'}, "Dimension labels on")
        if context.area is not None:
            context.area.tag_redraw()
        return {'FINISHED'}


def enable_dimensions():
    if CAD_OT_dimensions._handle is None:
        CAD_OT_dimensions._handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_dimensions, (), 'WINDOW', 'POST_PIXEL')


def disable_dimensions():
    if CAD_OT_dimensions._handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(CAD_OT_dimensions._handle, 'WINDOW')
        CAD_OT_dimensions._handle = None


# ---------------------------------------------------------------------------
# Panels
# ---------------------------------------------------------------------------

FEATURE_LABELS = {
    "pad": "Pad",
    "pocket": "Pocket",
    "chamfer": "Chamfer",
    "shell": "Shell",
    "boolean": "Boolean",
}


def _mm(value):
    return "%.1f mm" % (float(value) / MM)


class VIEW3D_PT_cad_sketch(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "CAD"
    bl_label = "Sketch"

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        for shape, label in (("RECT", "Rectangle"), ("CIRCLE", "Circle"), ("POLY", "Polygon")):
            row = col.row(align=True)
            row.scale_y = 2.0
            row.operator("cad.sketch_shape", text=label).shape = shape

        box = layout.box()
        box.label(text="Plane")
        row = box.row(align=True)
        row.scale_y = 1.8
        op = row.operator("cad.sketch_shape", text="Top")
        op.shape = 'RECT'
        op.plane = 'TOP'
        op = row.operator("cad.sketch_shape", text="Front")
        op.shape = 'RECT'
        op.plane = 'FRONT'
        op = row.operator("cad.sketch_shape", text="Right")
        op.shape = 'RECT'
        op.plane = 'RIGHT'
        row = box.row(align=True)
        row.scale_y = 1.8
        op = row.operator("cad.sketch_shape", text="On face under cursor", icon='SNAP_FACE')
        op.shape = 'RECT'
        op.plane = 'FACE'

        sketch_obj = selected_sketch(context)
        if sketch_obj is None:
            return
        sketch = get_sketch(sketch_obj)
        box = layout.box()
        box.label(text=sketch_obj.name, icon='CURVE_BEZCURVE')
        for index, shape in enumerate(sketch_shapes(sketch)):
            kind = shape.get("t")
            row = box.row(align=True)
            row.scale_y = 1.8
            row.label(text={"rect": "Rectangle", "circle": "Circle", "poly": "Polygon"}.get(kind, kind))
            if kind == "rect":
                for key, label in (("w", "W"), ("h", "H")):
                    sub = row.row(align=True)
                    minus = sub.operator("cad.sketch_set", text="-")
                    minus.shape_index = index
                    minus.key = key
                    minus.relative = -MM
                    plus = sub.operator("cad.sketch_set", text="+")
                    plus.shape_index = index
                    plus.key = key
                    plus.relative = MM
                    row.label(text="%s %s" % (label, _mm(shape.get(key, 0.0))))
            elif kind == "circle":
                sub = row.row(align=True)
                minus = sub.operator("cad.sketch_set", text="-")
                minus.shape_index = index
                minus.key = "r"
                minus.relative = -MM
                plus = sub.operator("cad.sketch_set", text="+")
                plus.shape_index = index
                plus.key = "r"
                plus.relative = MM
                row.label(text="R %s" % _mm(shape.get("r", 0.0)))


class VIEW3D_PT_cad_body(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "CAD"
    bl_label = "Body"

    def draw(self, context):
        layout = self.layout

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.new_part", text="New Part", icon='FILE_NEW')
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.import_mesh", text="Import", icon='IMPORT').fmt = 'STL'
        row.operator("cad.export", text="Export", icon='EXPORT').fmt = 'STL'
        row = col.row(align=True)
        row.scale_y = 1.6
        row.operator("cad.import_mesh", text="OBJ").fmt = 'OBJ'
        row.operator("cad.export", text="OBJ").fmt = 'OBJ'
        row.operator("cad.export", text="PLY").fmt = 'PLY'

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.pad", text="Pad", icon='MOD_SOLIDIFY')
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.pocket", text="Pocket", icon='MOD_BOOLEAN')
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.feature", text="Chamfer", icon='MOD_BEVEL').kind = 'chamfer'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.feature", text="Shell", icon='MOD_SOLIDIFY').kind = 'shell'

        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.boolean", text="Union", icon='MOD_BOOLEAN').mode = 'UNION'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.boolean", text="Subtract", icon='MOD_BOOLEAN').mode = 'DIFFERENCE'


class VIEW3D_PT_cad_tree(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "CAD"
    bl_label = "Feature Tree"

    def draw(self, context):
        layout = self.layout
        body = active_body(context)
        if body is None:
            layout.label(text="Select a body.")
            return

        features = get_features(body)
        box = layout.box()
        box.label(text=body.name, icon='MESH_DATA')
        if not features:
            box.label(text="No features.")
        for index, feature in enumerate(features):
            kind = feature.get("t", "?")
            col = box.column(align=True)
            row = col.row(align=True)
            row.scale_y = 1.8
            row.label(text="%d  %s" % (index + 1, FEATURE_LABELS.get(kind, kind)))

            if kind in {"pad", "pocket"}:
                row.operator("cad.feature_edit_value", text=_mm(feature.get("dist", 0.0))).index = index
                sub = row.row(align=True)
                minus = sub.operator("cad.feature_set", text="-")
                minus.index = index
                minus.key = "dist"
                minus.relative = -MM
                plus = sub.operator("cad.feature_set", text="+")
                plus.index = index
                plus.key = "dist"
                plus.relative = MM
            elif kind == "chamfer":
                row.operator("cad.feature_edit_value", text=_mm(feature.get("dist", 0.0))).index = index
                sub = row.row(align=True)
                minus = sub.operator("cad.feature_set", text="-")
                minus.index = index
                minus.key = "dist"
                minus.relative = -MM
                plus = sub.operator("cad.feature_set", text="+")
                plus.index = index
                plus.key = "dist"
                plus.relative = MM
            elif kind == "shell":
                row.operator("cad.feature_edit_value", text=_mm(feature.get("thickness", 0.0))).index = index
                sub = row.row(align=True)
                minus = sub.operator("cad.feature_set", text="-")
                minus.index = index
                minus.key = "thickness"
                minus.relative = -MM
                plus = sub.operator("cad.feature_set", text="+")
                plus.index = index
                plus.key = "thickness"
                plus.relative = MM
            else:
                row.label(text=feature.get("mode", ""))
            row.operator("cad.feature_delete", text="", icon='X').index = index

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.rebuild", icon='FILE_REFRESH')


class VIEW3D_PT_cad_view(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "CAD"
    bl_label = "View"

    def draw(self, context):
        layout = self.layout
        prefs = context.preferences

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.rail", text="Tool Rail", icon='TOPBAR')
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("cad.dimensions", text="Dimension Labels", icon='DRIVER_DISTANCE')

        box = layout.box()
        box.label(text="Interface size")
        box.prop(prefs.view, "ui_scale", text="Scale", slider=True)

        col = layout.column(align=True)
        for view, label in (("TOP", "Top"), ("FRONT", "Front"), ("RIGHT", "Right"),
                            ("USER", "3D View"), ("FRAME", "Frame All")):
            row = col.row(align=True)
            row.scale_y = 2.0
            row.operator("cad.view", text=label).view = view


# ---------------------------------------------------------------------------
# Startup tuning
# ---------------------------------------------------------------------------

_tuned = False

# Editor spaces that exist for animation, video or shading work. In a CAD app
# they are noise, so the layout gives their area to the console instead.
NON_CAD_UI = {
    "TIMELINE",
    "DOPESHEET",
    "ACTION",
    "NLA",
    "SEQUENCER",
    "CLIP",
    "CompositorNodeTree",
    "ShaderNodeTree",
    "TextureNodeTree",
}


def _apply_scene_units(scene):
    """Metric millimetres, grid snapping and a 10 mm grid."""
    if scene is None:
        return
    try:
        scene.unit_settings.system = 'METRIC'
        scene.unit_settings.length_unit = 'MILLIMETERS'
        scene.unit_settings.scale_length = 1.0
    except Exception:
        pass
    try:
        scene.tool_settings.use_snap = True
        scene.tool_settings.snap_elements_base = {'GRID'}
        scene.tool_settings.use_snap_grid_absolute = True
    except Exception:
        pass


def _setup_view3d(space):
    """Orthographic top view, 10 mm grid, sidebar open: a drafting board."""
    try:
        space.show_region_ui = True
    except Exception:
        pass
    try:
        space.shading.type = 'SOLID'
    except Exception:
        pass
    try:
        space.show_gizmo = False
    except Exception:
        pass
    overlay = getattr(space, "overlay", None)
    if overlay is not None:
        for attr, value in (("show_floor", True),
                            ("show_axis_x", True),
                            ("show_axis_y", True),
                            ("show_ortho_grid", True),
                            ("show_cursor", False),
                            ("show_text", False),
                            ("show_annotation", False)):
            try:
                setattr(overlay, attr, value)
            except Exception:
                pass
        try:
            overlay.grid_scale = 0.01
        except Exception:
            pass
    rv3d = getattr(space, "region_3d", None)
    if rv3d is not None:
        try:
            rv3d.view_perspective = 'ORTHO'
            rv3d.view_rotation = (1.0, 0.0, 0.0, 0.0)
            rv3d.view_location = (0.0, 0.0, 0.0)
            rv3d.view_distance = 0.55
        except Exception:
            pass


def setup_cad_workspace():
    """Trim the default Blender UI down to a single CAD workspace.

    Blender ships eleven workspaces built around animation, shading and video.
    This keeps the modeling one, renames it, swaps the animation timeline for
    the console, and points the viewport at the top view. Everything is plain
    data/operator use, so it is idempotent and safe to re-run.
    """
    wm = bpy.context.window_manager
    windows = getattr(wm, "windows", ())
    if not windows:
        return False
    window = windows[0]
    workspace = bpy.data.workspaces.get("Layout") or window.workspace
    if workspace is None:
        return False

    try:
        if window.workspace != workspace:
            window.workspace = workspace
    except Exception:
        pass
    if workspace.name in {"Layout", "CAD Layout"}:
        try:
            workspace.name = "CAD"
        except Exception:
            pass

    for screen in workspace.screens:
        for area in screen.areas:
            if area.ui_type in NON_CAD_UI:
                try:
                    area.ui_type = 'INFO'
                except Exception:
                    pass
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                _setup_view3d(area.spaces.active)

    try:
        enable_dimensions()
    except Exception:
        pass

    if len(bpy.data.workspaces) > 1:
        try:
            with bpy.context.temp_override(window=window, workspace=workspace):
                bpy.ops.workspace.delete_all_others()
        except Exception as ex:
            print("Tablet CAD: could not remove extra workspaces: %s" % ex)
    return True


def _tune_ui():
    global _tuned
    if _tuned:
        return
    _tuned = True
    try:
        prefs = bpy.context.preferences
        view = prefs.view
        if view.ui_scale < 1.3:
            view.ui_scale = 1.35
        if view.font_size < 15:
            view.font_size = 15
        if hasattr(view, "tooltip_size"):
            view.tooltip_size = 'LARGE'
        prefs.edit.undo_steps = min(prefs.edit.undo_steps, 32)
    except Exception:
        pass
    try:
        _apply_scene_units(bpy.context.scene)
    except Exception:
        pass


def _ui_setup_timer():
    """Wait until a window exists, then simplify the interface once."""
    if _tuned is False:
        _tune_ui()
    try:
        if setup_cad_workspace():
            return None
    except Exception as ex:
        print("Tablet CAD: workspace setup failed (%s)" % ex)
        return None
    return 1.0


@bpy.app.handlers.persistent
def _on_load(*_args):
    global _tuned
    _tuned = False  # A new file may bring new workspaces back.
    try:
        bpy.app.timers.unregister(_ui_setup_timer)
    except Exception:
        pass
    disable_dimensions()
    bpy.app.timers.register(_ui_setup_timer, first_interval=0.5)


classes = (
    CAD_OT_sketch_shape,
    CAD_OT_pad,
    CAD_OT_pocket,
    CAD_OT_feature,
    CAD_OT_boolean,
    CAD_OT_feature_set,
    CAD_OT_feature_edit_value,
    CAD_OT_feature_delete,
    CAD_OT_rebuild,
    CAD_OT_new_part,
    CAD_OT_export,
    CAD_OT_import,
    CAD_OT_sketch_set,
    CAD_OT_view,
    CAD_OT_rail,
    CAD_OT_dimensions,
    VIEW3D_PT_cad_sketch,
    VIEW3D_PT_cad_body,
    VIEW3D_PT_cad_tree,
    VIEW3D_PT_cad_view,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)
    _tune_ui()
    try:
        bpy.app.timers.register(_ui_setup_timer, first_interval=0.5)
    except Exception:
        pass


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    try:
        bpy.app.timers.unregister(_ui_setup_timer)
    except Exception:
        pass
    disable_dimensions()
