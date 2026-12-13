# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Dimension-driven parametric primitives for touch-first modeling.

Creates meshes from numeric parameters (width/height/depth/radius/segments/
bevel) stored as custom properties on the object, with a sidebar panel to
edit them and rebuild the mesh in place. The parameters are the source of
truth: changing a value and pressing Rebuild regenerates the mesh, which
keeps the workflow "type a number, see the result" instead of vertex
editing.
"""

if "bpy" in locals():
    import importlib

    importlib.reload(bmesh)
    importlib.reload(bpy)
else:
    import bmesh
    import bpy

bl_info = {
    "name": "Parametric Toolkit",
    "author": "Blender Foundation",
    "version": (1, 0, 0),
    "blender": (5, 0, 0),
    "location": "3D Viewport > Sidebar (N) > Parametric",
    "description": "Dimension-driven parametric primitives (box, cylinder) for touch-first modeling",
    "doc_url": "",
    "category": "Add Mesh",
}

PROP_BOX = "param_box"
PROP_CYLINDER = "param_cylinder"


def _set_params(obj, kind):
    """Initialize the custom properties of a parametric primitive."""
    obj["param_type"] = kind
    if kind == PROP_BOX:
        obj["param_w"] = 1.0
        obj["param_d"] = 1.0
        obj["param_h"] = 1.0
        obj["param_bevel"] = 0.0
        obj["param_segments"] = 1
    else:
        obj["param_r"] = 0.5
        obj["param_h"] = 1.0
        obj["param_segments"] = 32
    obj.id_properties_ui("param_w").update(min=0.001, soft_max=10.0)
    obj.id_properties_ui("param_d").update(min=0.001, soft_max=10.0)
    obj.id_properties_ui("param_h").update(min=0.001, soft_max=10.0)
    obj.id_properties_ui("param_r").update(min=0.001, soft_max=10.0)
    obj.id_properties_ui("param_bevel").update(min=0.0, soft_max=1.0)
    obj.id_properties_ui("param_segments").update(min=1, soft_max=256)


def _build_box(bm, w, d, h, bevel, segments):
    bmesh.ops.create_cube(bm, size=1.0)
    bm.verts.ensure_lookup_table()
    for vert in bm.verts:
        vert.co.x *= w
        vert.co.y *= d
        vert.co.z *= h
    if bevel > 0.0:
        bmesh.ops.bevel(
            bm,
            geom=bm.edges[:],
            offset=min(bevel, 0.5 * min(w, d, h)),
            segments=segments,
            affect='EDGES',
        )


def _build_cylinder(bm, r, h, segments):
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segments,
        radius1=r,
        radius2=r,
        depth=h,
    )


def _rebuild_mesh(obj):
    """Regenerate the object's mesh from its parametric properties."""
    kind = obj.get("param_type", PROP_BOX)
    bm = bmesh.new()
    if kind == PROP_BOX:
        _build_box(
            bm,
            obj.get("param_w", 1.0),
            obj.get("param_d", 1.0),
            obj.get("param_h", 1.0),
            obj.get("param_bevel", 0.0),
            int(obj.get("param_segments", 1)),
        )
    else:
        _build_cylinder(
            bm,
            obj.get("param_r", 0.5),
            obj.get("param_h", 1.0),
            int(obj.get("param_segments", 32)),
        )

    old_mesh = obj.data
    new_mesh = bpy.data.meshes.new(obj.name)
    bm.to_mesh(new_mesh)
    bm.free()
    obj.data = new_mesh
    if old_mesh.users == 0:
        bpy.data.meshes.remove(old_mesh)


class MESH_OT_parametric_add_box(bpy.types.Operator):
    """Add a dimension-driven box"""

    bl_idname = "mesh.parametric_add_box"
    bl_label = "Parametric Box"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def description(cls, context, properties):
        return "Add a box with editable dimensions"

    def execute(self, context):
        obj = self._add(context, PROP_BOX)
        if obj is None:
            return {'CANCELLED'}
        return {'FINISHED'}

    def _add(self, context, kind):
        bm = bmesh.new()
        _build_box(bm, 1.0, 1.0, 1.0, 0.0, 1)
        mesh = bpy.data.meshes.new("ParametricBox")
        bm.to_mesh(mesh)
        bm.free()
        obj = bpy.data.objects.new("ParametricBox", mesh)
        context.collection.objects.link(obj)
        _set_params(obj, kind)
        context.view_layer.objects.active = obj
        obj.select_set(True)
        return obj


class MESH_OT_parametric_add_cylinder(bpy.types.Operator):
    """Add a dimension-driven cylinder"""

    bl_idname = "mesh.parametric_add_cylinder"
    bl_label = "Parametric Cylinder"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        bm = bmesh.new()
        _build_cylinder(bm, 0.5, 1.0, 32)
        mesh = bpy.data.meshes.new("ParametricCylinder")
        bm.to_mesh(mesh)
        bm.free()
        obj = bpy.data.objects.new("ParametricCylinder", mesh)
        context.collection.objects.link(obj)
        _set_params(obj, PROP_CYLINDER)
        context.view_layer.objects.active = obj
        obj.select_set(True)
        return {'FINISHED'}


class MESH_OT_parametric_rebuild(bpy.types.Operator):
    """Rebuild the active parametric object from its parameters"""

    bl_idname = "mesh.parametric_rebuild"
    bl_label = "Rebuild"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def description(cls, context, properties):
        return "Regenerate the mesh from the current parameters"

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and "param_type" in obj

    def execute(self, context):
        _rebuild_mesh(context.active_object)
        return {'FINISHED'}


class VIEW3D_PT_parametric_toolkit(bpy.types.Panel):
    """Sidebar panel exposing the parametric properties"""

    bl_label = "Parametric Toolkit"
    bl_idname = "VIEW3D_PT_parametric_toolkit"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Parametric"

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT'}

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        if obj is None or obj.type != 'MESH' or "param_type" not in obj:
            col = layout.column(align=True)
            col.operator("mesh.parametric_add_box", icon='MESH_CUBE')
            col.operator("mesh.parametric_add_cylinder", icon='MESH_CYLINDER')
            return

        kind = obj["param_type"]
        col = layout.column(align=True)
        if kind == PROP_BOX:
            col.prop(obj, '["param_w"]', text="Width", slider=True)
            col.prop(obj, '["param_d"]', text="Depth", slider=True)
            col.prop(obj, '["param_h"]', text="Height", slider=True)
            col.prop(obj, '["param_bevel"]', text="Bevel", slider=True)
            col.prop(obj, '["param_segments"]', text="Bevel Segments")
        else:
            col.prop(obj, '["param_r"]', text="Radius", slider=True)
            col.prop(obj, '["param_h"]', text="Height", slider=True)
            col.prop(obj, '["param_segments"]', text="Segments")
        col.operator("mesh.parametric_rebuild", icon='FILE_REFRESH')


classes = (
    MESH_OT_parametric_add_box,
    MESH_OT_parametric_add_cylinder,
    MESH_OT_parametric_rebuild,
    VIEW3D_PT_parametric_toolkit,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()