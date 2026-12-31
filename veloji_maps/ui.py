"""The add-on's panel. It only calls the API's functions (A1-R1)."""
import textwrap


def _refresh_quest():
    import bpy
    from . import api
    running = api.quest_job().get("state") == "running"
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
    return 0.5 if running else None


def watch_quest():
    import bpy
    if not bpy.app.background and not bpy.app.timers.is_registered(_refresh_quest):
        bpy.app.timers.register(_refresh_quest, first_interval=0.25)


def stop_watching_quest():
    import bpy
    if bpy.app.timers.is_registered(_refresh_quest):
        bpy.app.timers.unregister(_refresh_quest)


def _feedback(col, result, width):
    def message(text):
        for line in textwrap.wrap(text, width):
            col.label(text=line)

    mode = "Benchmark" if result.get("mode") == "benchmark" else "Quest test"
    if not result.get("ok"):
        col.label(text=result.get("error", "Quest test failed"), icon="ERROR")
        message(result.get("fix") or "See the Quest setup guide.")
    elif result.get("state") == "running":
        col.label(text=f"{mode} • {result.get('elapsedS', 0):.0f} s", icon="TIME")
        message(result.get("progress", {}).get("phase") or "Starting…")
    elif result.get("state") == "done":
        col.label(text="Benchmark complete" if result.get("metrics") else "Map loaded on Quest", icon="CHECKMARK")
        m = result.get("metrics")
        if m:
            col.label(text=f"{m['fps']:.1f} fps • {m['frames']} frames • {m['seconds']:.1f} s")
            col.label(text=f"Frame p99    {m['frameP99Ms']:.2f} ms")
            gpu = f"{m['gpuP95Ms']:.2f} ms" if m.get("gpuP95Ms") is not None else "unavailable"
            col.label(text=f"GPU p95    {gpu}")
            col.label(text=f"Frames over 20.83 ms    {m['longFrames']}")
            dropped = m.get("droppedFrames")
            col.label(text=f"Dropped frames    {dropped if dropped is not None else 'unavailable'}")
            if m.get("peakMemoryMiB") is not None:
                col.label(text=f"Peak memory    {m['peakMemoryMiB']:.0f} MiB")
            for stretch in m.get("stretches", []):
                col.label(text=f"{stretch['fromM']/1000:.2f}–{stretch['toM']/1000:.2f} km   {stretch['fps']:.1f} fps")


def _launch(operator, action):
    result = action()
    if not result["ok"]:
        operator.report({"ERROR"}, result["fix"])
        return {"CANCELLED"}
    operator.report({"INFO"}, "Checking the saved project for Quest")
    return {"FINISHED"}


def classes():
    import bpy

    from . import api, scene

    class VELOJI_OT_test_on_quest(bpy.types.Operator):
        """Send the saved project's current build to Quest over USB"""
        bl_idname = "veloji.test_on_quest"
        bl_label = "Test on Quest"

        def execute(self, context):
            return _launch(self, api.test_on_quest)

    class VELOJI_OT_benchmark(bpy.types.Operator):
        """Remove the headset before starting this automated ride with viewpoint changes"""
        bl_idname = "veloji.benchmark"
        bl_label = "Benchmark"

        def invoke(self, context, event):
            return context.window_manager.invoke_confirm(
                self, event, title="Remove the headset before testing",
                message="The benchmark moves the viewpoint automatically.", confirm_text="Start Benchmark")

        def execute(self, context):
            return _launch(self, api.benchmark)

    from .facade import KINDS, DEFAULT_COLOUR

    class _SceneryTool:
        @classmethod
        def poll(cls, context):
            ob = context.active_object
            return (ob is not None and ob.type == "MESH" and ob.mode == "OBJECT"
                    and context.scene.get("veloji_quest_archive") is None)

        def invoke(self, context, event):
            self.target = context.active_object.name
            result = self.prepare(False)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            self.summary = self.describe(result)
            return context.window_manager.invoke_props_dialog(self, width=370)

        def execute(self, context):
            if context.active_object.name != self.target:
                self.report({"ERROR"}, "Select the original mesh and reopen the tool.")
                return {"CANCELLED"}
            result = self.prepare(True)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            self.report({"INFO"}, self.describe(result))
            return {"FINISHED"}

    class VELOJI_OT_prepare_facades(_SceneryTool, bpy.types.Operator):
        """Select vertical wall quads in Edit Mode, then return to Object Mode to assign the building shader"""
        bl_idname = "veloji.prepare_facades"
        bl_label = "Map Selected Walls"

        target: bpy.props.StringProperty(options={"HIDDEN"})
        summary: bpy.props.StringProperty(options={"HIDDEN"})
        changed = 0
        kind: bpy.props.EnumProperty(name="Style", items=[(k, k.title(), "") for k in KINDS])
        seed: bpy.props.FloatProperty(name="Variation", default=.5, min=0., max=1.)
        colour: bpy.props.FloatVectorProperty(name="Wall colour", subtype="COLOR", size=4,
                                               default=DEFAULT_COLOUR, min=0., max=1.)

        def prepare(self, apply):
            return api.prepare_facades(self.target, kind=self.kind, seed=self.seed,
                                       colour=list(self.colour), apply=apply)

        def describe(self, result):
            return f"{result['walls']} walls • {result['areaM2']:.2f} m²"

        def draw(self, context):
            self.layout.label(text=self.summary)
            for name in ("kind", "seed", "colour"):
                self.layout.prop(self, name)
            self.layout.label(text="Replaces selected faces’ UV0–2, Color and material.")
            self.layout.label(text="Procedural windows appear in the game.")

    class VELOJI_OT_repeat_ground(_SceneryTool, bpy.types.Operator):
        """Cut repeating UVs into tiles for the clamped ground sampler. Keep the source outside export"""
        bl_idname = "veloji.repeat_ground"
        bl_label = "Repeat Ground Offline"

        target: bpy.props.StringProperty(options={"HIDDEN"})
        summary: bpy.props.StringProperty(options={"HIDDEN"})
        changed = 0

        def prepare(self, apply):
            return api.repeat_ground(self.target, apply=apply)

        def describe(self, result):
            return (f"{result['tileCount']} tiles • {result['outputVertices']} vertices • "
                    f"{result['outputTriangles']} triangles")

        def draw(self, context):
            self.layout.label(text=self.summary)
            self.layout.label(text="The source stays hidden outside the export.")
            self.layout.label(text="Inspect tile seams and retest your frame time.")

    class VELOJI_OT_set_mesh_lod(bpy.types.Operator):
        """Select an alternate mesh, then the active base mesh. Edit distance or enter zero to detach"""
        bl_idname = "veloji.set_mesh_lod"
        bl_label = "Set Mesh Level"
        bl_options = {"REGISTER", "UNDO"}

        from_m: bpy.props.FloatProperty(name="From (m)", min=0, default=500, precision=3)
        base: bpy.props.StringProperty(options={"HIDDEN"})
        alternate: bpy.props.StringProperty(options={"HIDDEN"})

        @classmethod
        def poll(cls, context):
            return (_SceneryTool.poll(context) and len(context.selected_objects) == 2
                    and context.active_object in context.selected_objects
                    and all(o.type == "MESH" for o in context.selected_objects))

        def invoke(self, context, event):
            self.base = context.active_object.name
            other = next(o for o in context.selected_objects if o != context.active_object)
            self.alternate = other.name
            self.from_m = other.get("veloji_lod_from_mm", 500000) / 1000
            return context.window_manager.invoke_props_dialog(self, width=380)

        def draw(self, context):
            self.layout.label(text=f"Base: {self.base}")
            self.layout.label(text=f"Alternate: {self.alternate}")
            self.layout.prop(self, "from_m")
            self.layout.label(text="Replaces the whole group. Zero detaches the mesh.")
            self.layout.label(text="Detached meshes export separately.", icon="INFO")

        def execute(self, context):
            result = api.set_mesh_lod(self.base, self.alternate, round(self.from_m, 3), apply=True)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            self.report({"INFO"}, result["effect"])
            return {"FINISHED"}

    class _RouteTool:
        """Shows what a change of the whole route would do, and makes it on OK."""
        summary: bpy.props.StringProperty(options={"HIDDEN"})
        changed = 0

        @classmethod
        def poll(cls, context):
            return scene.route_object() is not None and context.scene.get("veloji_quest_archive") is None

        def invoke(self, context, event):
            result = self.change(False)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            self.summary = self.describe(result)
            return context.window_manager.invoke_props_dialog(self, width=420)

        def execute(self, context):
            result = self.change(True)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            self.report({"INFO"}, self.describe(result) if result["applied"] else "Nothing to change")
            return {"FINISHED"}

    class VELOJI_OT_smooth_route(_RouteTool, bpy.types.Operator):
        """Take the kinks out of the riding line, which jolt a rider at the edge of the road"""
        bl_idname = "veloji.smooth_route"
        bl_label = "Smooth Riding Line"

        def change(self, apply):
            return api.smooth_route(apply=apply)

        def describe(self, result):
            metres = result["kinksLengthM"]
            self.changed = result["segmentsChanged"]
            return f"Kinks on {metres['before']} → {metres['after']} m • Moves the line by up to {result['largestShiftM']:.2f} m"

        def draw(self, context):
            self.layout.label(text=self.summary)
            if self.changed:
                self.layout.label(text=f"New leaderboards for timed segments: {self.changed}", icon="INFO")

    class VELOJI_OT_fit_ride_widths(_RouteTool, bpy.types.Operator):
        """Set the ride widths to the drawn road: the selected meshes, or those with the road material"""
        bl_idname = "veloji.fit_ride_widths"
        bl_label = "Fit Ride Widths to Road"

        margin_m: bpy.props.FloatProperty(name="Margin inside the asphalt (m)", default=.35, min=0., max=5.)

        def change(self, apply):
            road = [o.name for o in bpy.context.selected_objects if o.type == "MESH"]
            return api.fit_ride_widths(objects=road or None, margin_m=self.margin_m, apply=apply)

        def describe(self, result):
            ride = result.get("fittedM", result["rideM"])
            widths = ["{left:.2f} m left, {right:.2f} m right".format(**pair) for pair in (result["asphaltM"], ride)]
            return f"Asphalt {widths[0]} • Ride now {widths[1]}"

        def draw(self, context):
            self.layout.label(text=self.summary)
            self.layout.prop(self, "margin_m")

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
            ride = self.layout.box()
            ride.label(text="Riding line")
            ride.operator_context = "INVOKE_DEFAULT"
            ride.operator("veloji.smooth_route")
            ride.operator("veloji.fit_ride_widths")
            tools = self.layout.box()
            tools.label(text="Scenery  •  Object Mode")
            actions = tools.column(align=True)
            actions.operator_context = "INVOKE_DEFAULT"
            actions.operator("veloji.prepare_facades")
            actions.operator("veloji.repeat_ground")
            tools.label(text="Select wall faces in Edit Mode first.", icon="INFO")
            tools.label(text="Select alternate, then base mesh.")
            tools.operator_context = "INVOKE_DEFAULT"
            tools.operator("veloji.set_mesh_lod")
            result = api.quest_job()
            box = self.layout.box()
            box.label(text="Quest  •  USB")
            if context.scene.get("veloji_quest_archive") is not None:
                box.label(text="Saved release • read only", icon="LOCKED")
                box.label(text="Quest loads its original scenery.")
            buttons = box.column(align=True)
            buttons.enabled = bool(st.get("hasMap")) and result.get("state") != "running"
            buttons.operator_context = "INVOKE_DEFAULT"
            buttons.operator("veloji.test_on_quest", text="Test on Quest", icon="PLAY")
            buttons.operator("veloji.benchmark", text="Benchmark", icon="TIME")
            note = box.column(align=True)
            note.label(text="Benchmark moves automatically.", icon="INFO")
            note.label(text="Remove the headset first.")
            if st.get("unsaved") and st.get("hasMap"):
                note.label(text="Save and build before testing.")
            _feedback(box.column(align=True), result, max(22, int(context.region.width / 8) - 5))

    from velojimaps.visual.gzipstrict import load_catalogue
    from velojimaps_visual import pack2
    from . import scene_visual
    catalogue = load_catalogue()
    foliage, cutouts = scene_visual.FOLIAGE, scene_visual.CUTOUTS
    names = {foliage: ("Alpha Cutout", "Two-sided leaves, fences or signs, lit by the app. Alpha below 0.30 is hidden"),
             scene_visual.BILLBOARD: ("Fixed Leaves", "Two-sided leaves with your own light in the colour attribute "
                                      "Color. They never turn. Alpha below 0.30 is hidden"),
             scene_visual.REPEAT: ("Repeating Photo", "A tiling photo on the first UV map"),
             scene_visual.BAKED: ("Baked Shadows", "A tiling photo on the first UV map and a shadow picture on the "
                                  "second, made by v.bake_shadows()")}
    choices = [(key, *names.get(key, (key, ""))) for key in catalogue]
    title = {key: name for key, name, _ in choices}

    def material_help(layout, key):
        if key not in names:
            return
        col = layout.column(align=True)
        if key in cutouts:
            cap = catalogue[key]["textures"]["photo"]["maxSize"]
            col.label(text="Both sides • Alpha ≥ 0.30")
            col.label(text=f"UV0 • sRGB RGBA • Up to {cap} × {cap}")
        if key == scene_visual.BILLBOARD:
            col.label(text="Not lit by the app • Light in Color, 0.8 = photo")
        col.label(text=f"Riders need app {pack2.MIN_APP}+ • Older apps show no meshes", icon="INFO")

    class VELOJI_OT_set_material(bpy.types.Operator):
        bl_idname = "veloji.set_material"
        bl_label = "Set Veloji Material"
        bl_options = {"REGISTER", "UNDO"}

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
            material_help(self.layout, self.key)
            if self.key in cutouts:
                if scene_visual.existing_mask(context.material):
                    self.layout.label(text="Existing colour and alpha image detected", icon="IMAGE_DATA")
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
            for notice in result.get("notices", ()):
                self.report({"WARNING"}, notice["message"])
            return {"FINISHED"}

    for entry in catalogue.values():
        for name, spec in entry["params"].items():
            options = {"name": name.title(), "min": spec["min"], "max": spec["max"], "default": spec["default"]}
            prop = (bpy.props.IntVectorProperty(size=4, **options) if spec["type"] == "rgbaE6"
                    else bpy.props.IntProperty(**options))
            VELOJI_OT_set_material.__annotations__[name] = prop

    class VELOJI_OT_set_picture_detail(bpy.types.Operator):
        bl_idname = "veloji.set_picture_detail"
        bl_label = "Set Picture Detail"
        bl_options = {"REGISTER", "UNDO"}

        image: bpy.props.StringProperty()
        detail: bpy.props.EnumProperty(name="Detail", items=[
            ("fine", "Fine", "Twice the size of Normal, for a photo that riders pass closely"),
            ("normal", "Normal", "Right for almost every photo"),
            ("light", "Light", "About half the size of Normal, for a photo that riders only see from afar")])

        def execute(self, context):
            result = api.set_picture_detail(self.image, self.detail)
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            return {"FINISHED"}

    class VELOJI_OT_set_picture_size(bpy.types.Operator):
        bl_idname = "veloji.set_picture_size"
        bl_label = "Set Largest Side"
        bl_options = {"REGISTER", "UNDO"}

        image: bpy.props.StringProperty()
        side: bpy.props.EnumProperty(name="Largest Side", items=[
            ("WHOLE", "Whole", "Every pixel of the picture"),
            *((str(side), str(side), f"At most {side} pixels a side. The picture's own file stays as it is")
              for side in reversed(scene_visual.SIDES))])

        def execute(self, context):
            result = api.set_picture_size(self.image, None if self.side == "WHOLE" else int(self.side))
            if not result["ok"]:
                self.report({"ERROR"}, result["fix"])
                return {"CANCELLED"}
            return {"FINISHED"}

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
            self.layout.operator("veloji.set_material", text=title.get(key, key) or "Choose material")
            if key == "mat.building@1":
                self.layout.label(text="Use Map Selected Walls for facade UVs.", icon="INFO")
            material_help(self.layout, key)
            if key in cutouts:
                mesh = getattr(context.object, "data", None)
                if hasattr(mesh, "uv_layers"):
                    if not mesh.uv_layers:
                        self.layout.label(text="Add a UV map for the cutout", icon="ERROR")
                    elif not mesh.uv_layers[0].active_render:
                        self.layout.label(text="Use UV0 for rendering to match export", icon="INFO")
                    if key == scene_visual.BILLBOARD and "Color" not in mesh.color_attributes:
                        self.layout.label(text="No Color yet: black here, plain photo in the game", icon="INFO")
            elif not key and foliage in catalogue and scene_visual.existing_mask(mat):
                self.layout.operator("veloji.set_material", text="Use Alpha Cutout", icon="IMAGE_ALPHA").key = foliage
            if mat.node_tree:
                for node in mat.node_tree.nodes:
                    if node.type == "TEX_IMAGE" and node.label.startswith("veloji:"):
                        col = self.layout.column()
                        col.label(text=node.label[7:].title())
                        col.template_ID(node, "image", open="image.open")
                        if key in scene_visual.PHOTOS and node.label == "veloji:photo" and node.image:
                            detail = node.image.get(scene_visual.DETAIL_KEY, "normal")
                            col.operator_menu_enum("veloji.set_picture_detail", "detail",
                                                   text=f"Detail: {str(detail).title()}").image = node.image.name
                            col.operator_menu_enum("veloji.set_picture_size", "side", text="Largest Side: {}".format(
                                node.image.get(scene_visual.SIDE_KEY, "Whole"))).image = node.image.name
                        if key == scene_visual.BAKED and node.label == "veloji:shadow" and not node.image:
                            col.label(text="Made by v.bake_shadows()")
                        if key in cutouts and node.label == "veloji:photo":
                            if not node.image:
                                col.label(text="Choose a linked RGBA image", icon="INFO")
                            elif node.image.packed_file:
                                col.label(text="Unpack this image before export", icon="ERROR")
                            else:
                                cap = catalogue[key]["textures"]["photo"]["maxSize"]
                                problem = scene_visual.foliage_problem(node.image, cap)
                                if problem:
                                    col.label(text=problem[1], icon="ERROR")

    return [VELOJI_OT_test_on_quest, VELOJI_OT_benchmark, VELOJI_OT_prepare_facades,
            VELOJI_OT_repeat_ground, VELOJI_OT_set_mesh_lod, VELOJI_OT_smooth_route, VELOJI_OT_fit_ride_widths,
            VELOJI_PT_maps, VELOJI_OT_set_material, VELOJI_OT_set_picture_detail, VELOJI_OT_set_picture_size,
            VELOJI_PT_material]
