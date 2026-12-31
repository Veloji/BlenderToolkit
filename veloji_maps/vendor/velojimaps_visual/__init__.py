"""The writers of the visual formats (FV/VISUAL.md): part of the reference writer (R162), with velojimaps.

numpy, never bpy (R137): the add-on runs them inside Blender, S3's generators and tests run them under Blender 5.3's
own python.exe as a plain interpreter. No author installs or runs them; any other writer writes the same formats from
the format description alone (R160). Every function is pure: the same inputs give the same bytes. Nothing here knows
who the author of a map is (R114).

Modules (S3.4.2): gz (the gzip profile and the 3 % rule), splat (vspl@1), mesh (vmesh@1), lean (how fine its numbers
are), pack2 and unpack2 (vmesh@2), texture (ktx2astc@1), index (vscn@1). The made-up scenery generator is in synth/.
"""

__version__ = "1.1.0"


class VisualError(ValueError):
    """A refusal of a writer, with the code of FV/VISUAL.md section 9 (the same code a reader gives for the file)."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
