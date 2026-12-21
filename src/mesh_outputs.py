import os
import re

import nuke  # type: ignore

MESH_FILES = {"obj": (".obj", ".mtl", ".png"), "glb": (".glb",)}
GEOMETRY_CLASSES = ("ReadGeo", "ReadGeo2")
READ_GLB_CLASS = re.compile(r"ReadGLB(?:_v([1-9][0-9]*))?")


def mesh_format(settings):
    output_format = settings.get("output_format", "").lower()
    return output_format if output_format in MESH_FILES else None


def mesh_extension(filename):
    extension = os.path.splitext(filename.split(" ")[0])[1].lower().lstrip(".")
    return extension if extension in MESH_FILES else None


def is_geometry_read(node):
    node_class = node.Class()
    return node_class in GEOMETRY_CLASSES or bool(READ_GLB_CLASS.fullmatch(node_class))


def is_read(node):
    return node.Class() == "Read" or is_geometry_read(node)


def read_glb_class():
    versions = []
    for path in nuke.plugins(nuke.ALL | nuke.NODIR, "ReadGLB*"):
        name = os.path.splitext(os.path.basename(path))[0]
        match = READ_GLB_CLASS.fullmatch(name)
        if match:
            versions.append((int(match[1] or 0), name))
    return max(versions)[1] if versions else None


def create_geometry_read(extension, node_class=None):
    if extension == "obj":
        return nuke.createNode(node_class or "ReadGeo", inpanel=False)
    node_class = node_class or read_glb_class()
    if not node_class:
        raise RuntimeError("The ReadGLB plugin is not available to load GLB files.")
    return nuke.createNode(node_class, inpanel=False)


def set_glb_timing(read, first_frame):
    if read.knob("first_frame") is not None and first_frame is not None:
        read["first_frame"].setValue(int(first_frame))
    if read.knob("fps") is not None:
        read["fps"].setValue(nuke.root()["fps"].value())
