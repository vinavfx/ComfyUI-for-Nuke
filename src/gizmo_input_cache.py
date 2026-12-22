# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import os

import nuke  # type: ignore

IGNORED_KNOBS = {
    "name",
    "label",
    "xpos",
    "ypos",
    "selected",
    "hide_input",
    "tile_color",
    "gl_color",
    "note_font",
    "note_font_size",
    "note_font_color",
    "bookmark",
    "postage_stamp",
    "postage_stamp_frame",
    "dope_sheet",
    "icon",
    "indicators",
    "help",
    "cached",
}


def belongs_to_gizmo(node):
    return node.parent().knob("comfyui_gizmo") is not None


def resolve_source(node):
    while node is not None and node.Class() in ("Input", "Dot"):
        if node.Class() == "Input":
            node = node.parent().input(int(node["number"].value()))
        else:
            node = node.input(0)
    return node


def describe_file(path):
    try:
        info = os.stat(path)
    except OSError:
        return path
    return path, info.st_mtime_ns, info.st_size


def describe_knob(knob, frames):
    value = knob.toScript()
    if isinstance(knob, nuke.File_Knob):
        paths = dict.fromkeys(knob.evaluate(frame) for frame in frames)
        return value, [describe_file(path) for path in paths if path]
    if isinstance(knob, nuke.Array_Knob) and knob.hasExpression():
        return value, [
            knob.valueAt(frame, index)
            for frame in frames
            for index in range(knob.arraySize())
        ]
    if isinstance(knob, nuke.EvalString_Knob):
        return value, knob.evaluate()
    return value


def describe_node(node):
    frames = range(node.firstFrame(), node.lastFrame() + 1)
    knobs = [
        (name, describe_knob(knob, frames))
        for name, knob in sorted(node.knobs().items())
        if name not in IGNORED_KNOBS
    ]
    children = []
    if hasattr(node, "nodes"):
        for child in node.nodes():
            inputs = [child.input(index) for index in range(child.inputs())]
            names = [source.name() if source else None for source in inputs]
            children.append((child.name(), names, describe_node(child)))
    return node.Class(), knobs, children


def describe_input(node, visited=None):
    visited = {} if visited is None else visited
    node = resolve_source(node)
    if node is None or node in visited:
        return visited.get(node)
    visited[node] = len(visited)
    inputs = [
        describe_input(node.input(index), visited) for index in range(node.inputs())
    ]
    return describe_node(node), inputs
