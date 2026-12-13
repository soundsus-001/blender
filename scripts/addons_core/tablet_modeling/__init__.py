# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Tablet modeling UI: a touch-first, dimension-driven front end for Blender.

The goal is a Shapr3D-like workflow on a tablet:

- Big on-screen tool rail, one tap per tool, no hover-dependent menus.
- Primitives are *parametric*: dimensions live as custom properties and the
  mesh is regenerated from them, so numbers stay the source of truth.
- Dimensions are edited with steppers and sliders in a sidebar panel, and the
  result is visible immediately, without a confirm step.
- Metric units in millimetres, orthographic grid views, snapping on.

Everything here is plain Python on top of the existing operators, so it works
with any Blender build of the same version and does not need C changes.
"""

import math

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector

bl_info = {
    "name": "Tablet Modeling",
    "author": "Blender Foundation",
    "version": (1, 1, 0),
    "blender": (5, 0, 0),
    "location": "3D Viewport > Sidebar (N) > Model, and the on-screen tool rail",
    "description": "Dimension-driven parametric primitives and a touch-first tool rail",
    "category": "Add Mesh",
}

# ---------------------------------------------------------------------------
# Parameters and mesh generation
# ---------------------------------------------------------------------------

KINDS = (
    ("BOX", "Box", "Rectangular block"),
    ("CYLINDER", "Cylinder", "Cylinder or cone"),
    ("SPHERE", "Sphere", "Sphere"),
)

PM_KIND = "pm_kind"
PM_SIZE = "pm_size"  # FloatVectorProperty: x, y, z (in scene units)
PM_RADIUS = "pm_radius"
PM_SEGMENTS = "pm_segments"
PM_BEVEL = "pm_bevel"


def _ensure_props(obj):
    """Make sure a parametric object carries its parameter properties."""
    if PM_KIND in obj:
        return
    obj[PM_KIND] = "BOX"
    obj[PM_SIZE] = (1.0, 1.0, 1.0)
    obj[PM_RADIUS] = 0.5
    obj[PM_SEGMENTS] = 32
    obj[PM_BEVEL] = 0.0


def build_mesh(obj):
    """(Re)build the objects mesh from its parametric properties."""
    kind = obj.get(PM_KIND, "BOX")
    sx, sy, sz = obj.get(PM_SIZE, (1.0, 1.0, 1.0))
    radius = float(obj.get(PM_RADIUS, 0.5))
    segments = int(obj.get(PM_SEGMENTS, 32))
    bevel = float(obj.get(PM_BEVEL, 0.0))

    bm = bmesh.new()
    if kind == "BOX":
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=Vector((sx, sy, sz)), verts=bm.verts)
        # Sit the box on the grid plane, like a part on a build plate.
        bmesh.ops.translate(bm, vec=Vector((0.0, 0.0, sz * 0.5)), verts=bm.verts)
        if bevel > 0.0:
            bmesh.ops.bevel(bm,
                            geom=list(bm.verts) + list(bm.edges),
                            offset=min(bevel, min(sx, sy, sz) * 0.49),
                            segments=3,
                            affect='EDGES',
                            profile=0.5)
    elif kind == "CYLINDER":
        bmesh.ops.create_cone(bm,
                              cap_ends=True,
                              cap_tris=False,
                              segments=max(3, segments),
                              radius1=radius,
                              radius2=radius,
                              depth=sz)
        bmesh.ops.scale(bm, vec=Vector((sx / max(radius * 2.0, 1e-6),
                                        sy / max(radius * 2.0, 1e-6),
                                        1.0)),
                        verts=bm.verts)
        bmesh.ops.translate(bm, vec=Vector((0.0, 0.0, sz * 0.5)), verts=bm.verts)
        if bevel > 0.0:
            bmesh.ops.bevel(bm,
                            geom=[e for e in bm.edges if e.calc_length() > 1e-6],
                            offset=min(bevel, radius * 0.49),
                            segments=3,
                            affect='EDGES',
                            profile=0.5)
    else:  # SPHERE
        bmesh.ops.create_uvsphere(bm,
                                  u_segments=max(8, segments),
                                  v_segments=max(4, segments // 2),
                                  radius=radius)
        bmesh.ops.scale(bm, vec=Vector((sx / max(radius * 2.0, 1e-6),
                                        sy / max(radius * 2.0, 1e-6),
                                        sz / max(radius * 2.0, 1e-6))),
                        verts=bm.verts)
        bmesh.ops.translate(bm, vec=Vector((0.0, 0.0, sz * 0.5)), verts=bm.verts)

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def _new_parametric(name, kind, size, radius, segments):
    mesh = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj[PM_KIND] = kind
    obj[PM_SIZE] = size
    obj[PM_RADIUS] = radius
    obj[PM_SEGMENTS] = segments
    obj[PM_BEVEL] = 0.0
    build_mesh(obj)
    return obj


def _selection_center():
    """World-space point to place a new primitive at: the view centre on Z=0."""
    context = bpy.context
    space = context.space_data
    region = context.region
    rv3d = context.region_data
    if space is not None and space.type == 'VIEW_3D' and region is not None and rv3d is not None:
        depth = rv3d.view_distance
        center = rv3d.view_location
        if rv3d.view_perspective == 'ORTHO' and space.region_3d is not None:
            point = Vector((center.x, center.y, 0.0))
            del depth
            return point
        point = view3d_utils.region_2d_to_location_3d(
            region, rv3d, (region.width * 0.5, region.height * 0.5), Vector(center))
        point.z = 0.0
        return point
    return Vector((0.0, 0.0, 0.0))


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------


class OBJECT_OT_pm_add(bpy.types.Operator):
    """Add a parametric primitive at the view centre"""

    bl_idname = "object.pm_add"
    bl_label = "Add Parametric Primitive"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(name="Kind",
                       items=KINDS,
                       default="BOX")
    size: FloatProperty(name="Size", default=0.1, subtype='DISTANCE', unit='LENGTH')
    radius: FloatProperty(name="Radius", default=0.05, subtype='DISTANCE', unit='LENGTH')
    segments: IntProperty(name="Segments", default=32, min=3, max=128)

    def execute(self, context):
        size = self.size
        if self.kind == "BOX":
            dims = (size, size, size)
        elif self.kind == "CYLINDER":
            dims = (self.radius * 2.0, self.radius * 2.0, size)
        else:
            dims = (self.radius * 2.0, self.radius * 2.0, self.radius * 2.0)

        name = {"BOX": "Box", "CYLINDER": "Cylinder", "SPHERE": "Sphere"}[self.kind]
        obj = _new_parametric(name, self.kind, dims, self.radius, self.segments)
        obj.location = _selection_center()

        for other in context.selected_objects:
            other.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {'FINISHED'}


class OBJECT_OT_pm_rebuild(bpy.types.Operator):
    """Regenerate the mesh of the selected parametric object"""

    bl_idname = "object.pm_rebuild"
    bl_label = "Rebuild"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        objects = [o for o in context.selected_objects if o.type == 'MESH' and PM_KIND in o]
        if not objects:
            self.report({'WARNING'}, "Select a parametric object (Box, Cylinder or Sphere)")
            return {'CANCELLED'}
        for obj in objects:
            build_mesh(obj)
        return {'FINISHED'}


class OBJECT_OT_pm_set_dimension(bpy.types.Operator):
    """Change one dimension of the selected parametric object and rebuild it"""

    bl_idname = "object.pm_set_dimension"
    bl_label = "Set Dimension"
    bl_options = {'REGISTER', 'UNDO'}

    axis: IntProperty(name="Axis", default=0, min=0, max=2)
    value: FloatProperty(name="Value", default=0.1, subtype='DISTANCE', unit='LENGTH')
    relative: FloatProperty(name="Step", default=0.0, subtype='DISTANCE', unit='LENGTH')

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH' or PM_KIND not in obj:
            self.report({'WARNING'}, "Select a parametric object")
            return {'CANCELLED'}
        dims = list(obj.get(PM_SIZE, (1.0, 1.0, 1.0)))
        new_value = self.value + self.relative
        if new_value <= 1e-5:
            new_value = 1e-5
        dims[self.axis] = new_value
        obj[PM_SIZE] = dims
        if obj.get(PM_KIND) == "CYLINDER" and self.axis < 2:
            obj[PM_RADIUS] = max(dims[0], dims[1]) * 0.5
        build_mesh(obj)
        return {'FINISHED'}


class OBJECT_OT_pm_set_param(bpy.types.Operator):
    """Change a scalar parameter (radius, segments, bevel) and rebuild"""

    bl_idname = "object.pm_set_param"
    bl_label = "Set Parameter"
    bl_options = {'REGISTER', 'UNDO'}

    param: EnumProperty(name="Parameter",
                        items=(("RADIUS", "Radius", ""),
                               ("SEGMENTS", "Segments", ""),
                               ("BEVEL", "Bevel", "")))
    value: FloatProperty(name="Value", default=0.0)
    relative: FloatProperty(name="Step", default=0.0)

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH' or PM_KIND not in obj:
            self.report({'WARNING'}, "Select a parametric object")
            return {'CANCELLED'}
        new_value = self.value + self.relative
        if self.param == "RADIUS":
            obj[PM_RADIUS] = max(1e-5, new_value)
        elif self.param == "SEGMENTS":
            obj[PM_SEGMENTS] = max(3, int(round(new_value)))
        else:
            obj[PM_BEVEL] = max(0.0, new_value)
        build_mesh(obj)
        return {'FINISHED'}


class MESH_OT_pm_apply_scale(bpy.types.Operator):
    """Bake the object scale into the mesh so dimensions become absolute"""

    bl_idname = "mesh.pm_apply_scale"
    bl_label = "Apply Scale"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        for obj in [o for o in context.selected_objects if o.type == 'MESH']:
            obj.data.transform(Matrix.Diagonal(obj.scale).to_4x4())
            obj.scale = (1.0, 1.0, 1.0)
            obj.data.update()
        return {'FINISHED'}


class OBJECT_OT_pm_boolean(bpy.types.Operator):
    """Combine the selected objects with a boolean, keeping the active object"""

    bl_idname = "object.pm_boolean"
    bl_label = "Boolean"
    bl_options = {'REGISTER', 'UNDO'}

    operation: EnumProperty(name="Operation",
                            items=(("UNION", "Union", ""),
                                   ("DIFFERENCE", "Difference", ""),
                                   ("INTERSECT", "Intersect", "")))
    apply_now: BoolProperty(name="Apply", default=True)

    def execute(self, context):
        selected = [o for o in context.selected_objects if o.type == 'MESH']
        active = context.active_object
        if len(selected) < 2 or active is None or active.type != 'MESH':
            self.report({'WARNING'}, "Select at least two meshes, active object last")
            return {'CANCELLED'}
        others = [o for o in selected if o is not active]
        mod = active.modifiers.new(name="Boolean", type='BOOLEAN')
        mod.operation = self.operation
        mod.operand_type = 'OBJECT'
        mod.object = others[0]
        if self.apply_now:
            bpy.context.view_layer.objects.active = active
            bpy.ops.object.modifier_apply(modifier=mod.name)
            for other in others[1:]:
                mod = active.modifiers.new(name="Boolean", type='BOOLEAN')
                mod.operation = self.operation
                mod.object = other
                bpy.ops.object.modifier_apply(modifier=mod.name)
            for other in others:
                bpy.data.objects.remove(other, do_unlink=True)
        return {'FINISHED'}


class VIEW3D_OT_pm_view(bpy.types.Operator):
    """Switch to a standard orthographic view and frame the selection"""

    bl_idname = "view3d.pm_view"
    bl_label = "Standard View"

    view: EnumProperty(name="View",
                       items=(("TOP", "Top", ""),
                              ("FRONT", "Front", ""),
                              ("RIGHT", "Right", ""),
                              ("USER", "User", ""),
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
        space = context.space_data
        if self.view == "TOP":
            rv3d.view_rotation = (1.0, 0.0, 0.0, 0.0)
        elif self.view == "FRONT":
            rv3d.view_rotation = Matrix.Rotation(math.radians(90.0), 4, 'X').to_quaternion()
        elif self.view == "RIGHT":
            rv3d.view_rotation = Matrix.Rotation(math.radians(90.0), 4, 'Z').to_quaternion()
        else:
            rv3d.view_perspective = 'PERSP'
        if space is not None and space.overlay is not None:
            space.overlay.show_floor = True
            space.overlay.show_axis_x = True
            space.overlay.show_axis_y = True
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# On-screen tool rail
# ---------------------------------------------------------------------------

RAIL_WIDTH = 92
RAIL_MARGIN = 12
BUTTON_HEIGHT = 64
BUTTON_GAP = 10

RAIL_ITEMS = (
    ("add_box", "Box"),
    ("add_cylinder", "Cyl"),
    ("add_sphere", "Sph"),
    ("move", "Move"),
    ("rotate", "Rot"),
    ("scale", "Scale"),
    ("extrude", "Extr"),
    ("bevel", "Bev"),
    ("boolean", "Bool"),
    ("measure", "Meas"),
    ("view", "View"),
    ("panel", "N"),
)


def _rail_rects(region_height):
    """Button rectangles in region coordinates, top to bottom."""
    rects = []
    y = region_height - RAIL_MARGIN - BUTTON_HEIGHT
    for key, label in RAIL_ITEMS:
        rects.append((key, label, RAIL_MARGIN, y, RAIL_WIDTH, BUTTON_HEIGHT))
        y -= BUTTON_HEIGHT + BUTTON_GAP
    return rects


class VIEW3D_OT_pm_rail(bpy.types.Operator):
    """Show the touch tool rail over the viewport (tap a tool to use it)"""

    bl_idname = "view3d.pm_rail"
    bl_label = "Tool Rail"
    bl_options = {'REGISTER'}

    _handle = None
    _active_rect = None

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def _draw(self, context):
        if context.area is None:
            return
        region = context.region
        if region is None:
            return
        import blf
        import gpu
        from gpu_extras.batch import batch_for_shader

        width = region.width
        height = region.height
        del width

        rects = _rail_rects(height)
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')

        # Translucent rail background.
        prev_blend = gpu.state.blend_get()
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE')

        bg = [(RAIL_MARGIN - 6, RAIL_MARGIN - 6),
              (RAIL_MARGIN + RAIL_WIDTH + 6, RAIL_MARGIN - 6),
              (RAIL_MARGIN + RAIL_WIDTH + 6, height - RAIL_MARGIN + 6),
              (RAIL_MARGIN - 6, height - RAIL_MARGIN + 6)]
        indices = ((0, 1, 2), (0, 2, 3))
        batch = batch_for_shader(shader, 'TRIS', {"pos": bg}, indices=indices)
        shader.bind()
        shader.uniform_float("color", (0.06, 0.06, 0.07, 0.85))
        batch.draw(shader)

        for key, label, x, y, bw, bh in rects:
            hovered = self._active_rect == key
            color = (0.22, 0.45, 0.75, 0.95) if hovered else (0.16, 0.17, 0.20, 0.95)
            quad = ((x, y), (x + bw, y), (x + bw, y + bh), (x, y + bh))
            batch = batch_for_shader(shader, 'TRIS', {"pos": quad}, indices=indices)
            shader.bind()
            shader.uniform_float("color", color)
            batch.draw(shader)

            font_id = 0
            blf.size(font_id, 20)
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
        if key == "add_box":
            bpy.ops.object.pm_add(kind='BOX')
        elif key == "add_cylinder":
            bpy.ops.object.pm_add(kind='CYLINDER')
        elif key == "add_sphere":
            bpy.ops.object.pm_add(kind='SPHERE')
        elif key in {"move", "rotate", "scale"}:
            with context.temp_override(area=context.area):
                if key == "move":
                    bpy.ops.wm.tool_set_by_id(name="builtin.move")
                elif key == "rotate":
                    bpy.ops.wm.tool_set_by_id(name="builtin.rotate")
                else:
                    bpy.ops.wm.tool_set_by_id(name="builtin.scale")
        elif key == "extrude":
            bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0.0, 0.0, 0.0)})
        elif key == "bevel":
            bpy.ops.mesh.bevel(offset_type='OFFSET', offset=0.002, segments=2)
        elif key == "boolean":
            bpy.ops.object.pm_boolean(operation='UNION')
        elif key == "measure":
            with context.temp_override(area=context.area):
                bpy.ops.wm.tool_set_by_id(name="builtin.measure")
        elif key == "view":
            bpy.ops.view3d.pm_view(view='FRAME')
        elif key == "panel":
            if space is not None:
                space.show_region_ui = not space.show_region_ui

    def modal(self, context, event):
        if event.type in {'ESC'}:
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

        if event.type in {'LEFTMOUSE', 'LEFTMOUSE_BUTTON'} and event.value == 'PRESS':
            key = self._hit(context.region, event.mouse_region_x, event.mouse_region_y)
            if key is not None:
                self._run(context, key)
                if context.area is not None:
                    context.area.tag_redraw()
                return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}

    def _finish(self, context):
        if VIEW3D_OT_pm_rail._handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(VIEW3D_OT_pm_rail._handle, 'WINDOW')
            VIEW3D_OT_pm_rail._handle = None
        VIEW3D_OT_pm_rail._active_rect = None
        if context.area is not None:
            context.area.tag_redraw()

    def invoke(self, context, event):
        if VIEW3D_OT_pm_rail._handle is not None:
            self._finish(context)
            self.report({'INFO'}, "Tool rail hidden")
            return {'FINISHED'}
        VIEW3D_OT_pm_rail._handle = bpy.types.SpaceView3D.draw_handler_add(
            self._draw, (context,), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        self.report({'INFO'}, "Tool rail shown, press Esc to hide")
        return {'RUNNING_MODAL'}


# ---------------------------------------------------------------------------
# Sidebar panel
# ---------------------------------------------------------------------------


class VIEW3D_PT_pm_model(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Model"
    bl_label = "Model"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = False

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.2
        row.operator("object.pm_add", text="Box", icon='MESH_CUBE').kind = 'BOX'
        row = col.row(align=True)
        row.scale_y = 2.2
        row.operator("object.pm_add", text="Cylinder", icon='MESH_CYLINDER').kind = 'CYLINDER'
        row = col.row(align=True)
        row.scale_y = 2.2
        row.operator("object.pm_add", text="Sphere", icon='MESH_UVSPHERE').kind = 'SPHERE'

        obj = context.active_object
        if obj is None or obj.type != 'MESH' or PM_KIND not in obj:
            box = layout.box()
            col = box.column()
            col.label(text="Tap a shape to add it.")
            col.label(text="Dimensions appear here.")
            return

        _ensure_props(obj)
        dims = list(obj.get(PM_SIZE, (1.0, 1.0, 1.0)))
        labels = ("Width (X)", "Depth (Y)", "Height (Z)")

        box = layout.box()
        box.label(text=obj.name, icon='MESH_DATA')
        for axis in range(3):
            row = box.row(align=True)
            row.scale_y = 2.0
            op = row.operator("object.pm_set_dimension", text="%s %.0f mm" % (
                labels[axis].split()[0], dims[axis] * 1000.0))
            op.axis = axis
            op.value = dims[axis]
            sub = row.row(align=True)
            sub.scale_y = 2.0
            minus = sub.operator("object.pm_set_dimension", text="−")
            minus.axis = axis
            minus.value = dims[axis]
            minus.relative = -0.005
            plus = sub.operator("object.pm_set_dimension", text="+")
            plus.axis = axis
            plus.value = dims[axis]
            plus.relative = 0.005

        if obj.get(PM_KIND) in {"CYLINDER", "SPHERE"}:
            row = box.row(align=True)
            row.scale_y = 1.8
            sub = row.row(align=True)
            minus = sub.operator("object.pm_set_param", text="− Radius")
            minus.param = 'RADIUS'
            minus.value = float(obj.get(PM_RADIUS, 0.05))
            minus.relative = -0.005
            plus = sub.operator("object.pm_set_param", text="+ Radius")
            plus.param = 'RADIUS'
            plus.value = float(obj.get(PM_RADIUS, 0.05))
            plus.relative = 0.005

        row = box.row(align=True)
        row.scale_y = 1.8
        row.prop(obj, '["%s"]' % PM_BEVEL, text="Bevel")

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("object.pm_rebuild", icon='FILE_REFRESH')
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("object.pm_boolean", text="Union", icon='MOD_BOOLEAN').operation = 'UNION'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("object.pm_boolean", text="Subtract",
                     icon='MOD_BOOLEAN').operation = 'DIFFERENCE'


class VIEW3D_PT_pm_view(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Model"
    bl_label = "View"

    def draw(self, context):
        layout = self.layout
        prefs = context.preferences

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("view3d.pm_rail", text="Tool Rail", icon='TOPBAR')

        box = layout.box()
        box.label(text="Interface size")
        box.prop(prefs.view, "ui_scale", text="Scale", slider=True)

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("view3d.pm_view", text="Top").view = 'TOP'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("view3d.pm_view", text="Front").view = 'FRONT'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("view3d.pm_view", text="Right").view = 'RIGHT'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("view3d.pm_view", text="3D View", icon='VIEW3D').view = 'USER'
        row = col.row(align=True)
        row.scale_y = 2.0
        row.operator("view3d.pm_view", text="Frame All", icon='ZOOM_ALL').view = 'FRAME'


# ---------------------------------------------------------------------------
# Startup tuning
# ---------------------------------------------------------------------------

_tuned = False


def _tune_ui():
    """One-time per session: millimetres, touch-sized UI, tablet navigation."""
    global _tuned
    if _tuned:
        return
    _tuned = True
    try:
        _tune_ui_impl()
    except Exception:
        # Registering happens before a window exists on some platforms, and UI
        # preferences are not always reachable from the limited context there.
        pass


def _tune_ui_impl():
    prefs = bpy.context.preferences
    view = prefs.view
    # Blender's default UI is finger-hostile on a 12-15" tablet.
    try:
        if view.ui_scale < 1.3:
            view.ui_scale = 1.35
        if view.font_size < 15:
            view.font_size = 15
    except Exception:
        pass
    try:
        if hasattr(view, "tooltip_size"):
            view.tooltip_size = 'LARGE'
    except Exception:
        pass

    scene = bpy.context.scene
    if scene is not None:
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

    # Keep undo bounded: a long tablet session otherwise eats RAM.
    try:
        prefs.edit.undo_steps = min(prefs.edit.undo_steps, 32)
    except Exception:
        pass


@bpy.app.handlers.persistent
def _on_load(*_args):
    _tune_ui()


classes = (
    OBJECT_OT_pm_add,
    OBJECT_OT_pm_rebuild,
    OBJECT_OT_pm_set_dimension,
    OBJECT_OT_pm_set_param,
    MESH_OT_pm_apply_scale,
    OBJECT_OT_pm_boolean,
    VIEW3D_OT_pm_view,
    VIEW3D_OT_pm_rail,
    VIEW3D_PT_pm_model,
    VIEW3D_PT_pm_view,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)
    _tune_ui()


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
