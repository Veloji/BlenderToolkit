"""The add-on's panel. It only calls the API's functions (A1-R1)."""


def classes():
    import bpy

    from . import api

    class VELOJI_PT_maps(bpy.types.Panel):
        bl_label = "Veloji Maps"
        bl_idname = "VELOJI_PT_maps"
        bl_space_type = "VIEW_3D"
        bl_region_type = "UI"
        bl_category = "Veloji"

        def draw(self, context):
            st = api.status()
            col = self.layout.column()
            if not st.get("ok"):
                col.label(text=st.get("error", "not ready"), icon="ERROR")
                return
            col.label(text=f"Add-on {st['addon']}, Blender {st['blender']}")
            col.label(text="A map is open" if st.get("hasMap") else "No map in this file")

    from velojimaps.visual.gzipstrict import load_catalogue
    catalogue = load_catalogue()
    choices = [(key, key, "") for key in catalogue]

    class VELOJI_OT_set_material(bpy.types.Operator):
        bl_idname = "veloji.set_material"
        bl_label = "Set Veloji Material"
        bl_options = {"REGISTER"}

        key: bpy.props.EnumProperty(name="Material", items=choices)

        def invoke(self, context, event):
            mat = context.material
            if not self.properties.is_property_set("key"):
                stored = mat.get("veloji_material")
                self.key = stored if stored in catalogue else "mat.plain@1"
            params = mat.get("veloji_params", {}) if self.key == mat.get("veloji_material") else {}
            for name, spec in catalogue[self.key]["params"].items():
                setattr(self, name, params.get(name, spec["default"]))
            return context.window_manager.invoke_props_dialog(self)

        def draw(self, context):
            self.layout.prop(self, "key")
            for name in catalogue[self.key]["params"]:
                self.layout.prop(self, name)

        def execute(self, context):
            if context.material is None:
                return {"CANCELLED"}
            params = {}
            for name, spec in catalogue[self.key]["params"].items():
                val = getattr(self, name)
                params[name] = list(val) if spec["type"] == "rgbaE6" else val
            result = api.set_material(context.material.name, self.key, params)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            return {"FINISHED"}

    for entry in catalogue.values():
        for name, spec in entry["params"].items():
            options = {"name": name.title(), "min": spec["min"], "max": spec["max"], "default": spec["default"]}
            prop = (bpy.props.IntVectorProperty(size=4, **options) if spec["type"] == "rgbaE6"
                    else bpy.props.IntProperty(**options))
            VELOJI_OT_set_material.__annotations__[name] = prop

    class VELOJI_PT_material(bpy.types.Panel):
        bl_label = "Veloji Material"
        bl_idname = "VELOJI_PT_material"
        bl_space_type = "PROPERTIES"
        bl_region_type = "WINDOW"
        bl_context = "material"

        @classmethod
        def poll(cls, context):
            return context.material is not None

        def draw(self, context):
            mat = context.material
            key = mat.get("veloji_material")
            self.layout.operator("veloji.set_material", text=key or "Choose material")
            if mat.node_tree:
                for node in mat.node_tree.nodes:
                    if node.type == "TEX_IMAGE" and node.label.startswith("veloji:"):
                        col = self.layout.column()
                        col.label(text=node.label[7:].title())
                        col.template_ID(node, "image", open="image.open")

    return [VELOJI_PT_maps, VELOJI_OT_set_material, VELOJI_PT_material]
