"""Veloji Maps: a Blender add-on that generates and previews a Veloji map. It never talks to Veloji's backend (R116).

Importing this package changes nothing and imports no bpy (R92, C1-05): bpy, sys.path, the alias `veloji_maps`, the
Blender command line `veloji` and the panel are set inside register() and taken back in unregister(). Code inside the
add-on imports its own modules relatively. A job's child process puts the add-on's parent folder and <add-on>/vendor
on sys.path and imports veloji_maps.<module>; it never calls register().
"""

_state = {"classes": [], "cli": [], "vendor": None, "alias": None, "registered": False}


def _command_line(argv):
    """`blender -b [<file.blend>] --command veloji <function> <json>`: one JSON line out; exit 0 when ok, else 1."""
    from . import api
    return api.command_line(argv)


def _forget_older_modules():
    """An update made while the add-on is off: Blender executes this file again and nothing else, so the old version's
    api, ui and the others would stay in use until a restart. Drop them once, before the first register() after this
    file was executed. Disabling and enabling executes nothing, and the modules in use stay."""
    import sys

    if not _state["registered"]:
        for name in [n for n in sys.modules if n.startswith(__name__ + ".")]:
            del sys.modules[name]
            globals().pop(name[len(__name__) + 1:].split(".")[0], None)
        _state["registered"] = True


def register():
    import os
    import sys

    import bpy

    _forget_older_modules()
    from . import api, ui

    vendor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
    api.use_vendor(vendor)
    if api.FOREIGN_LIBRARY is None and vendor not in sys.path:
        sys.path.insert(0, vendor)
        _state["vendor"] = vendor
    for cls in ui.classes():
        bpy.utils.register_class(cls)
        _state["classes"].append(cls)
    _state["cli"].append(bpy.utils.register_cli_command("veloji", _command_line))
    sys.modules["veloji_maps"] = api
    _state["alias"] = api


def unregister():
    import sys

    import bpy

    from . import ui
    ui.stop_watching_quest()
    for cmd in _state["cli"]:
        bpy.utils.unregister_cli_command(cmd)
    _state["cli"].clear()
    for cls in reversed(_state["classes"]):
        bpy.utils.unregister_class(cls)
    _state["classes"].clear()
    if _state["alias"] is not None and sys.modules.get("veloji_maps") is _state["alias"]:
        del sys.modules["veloji_maps"]
    _state["alias"] = None
    if _state["vendor"] in sys.path:
        sys.path.remove(_state["vendor"])
    _state["vendor"] = None
