# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import os
import math
import re
import shutil

import nuke  # type: ignore
from time import time

from ..nuke_util.colors import get_tile_color_hsv, set_tile_color_hsv
from ..nuke_util.graph import get_output_connections
from ..nuke_util.media_names import get_sequence_stem
from ..nuke_util.paths import get_project_path
from ..nuke_util.pyside import QtCore
from ..nuke_util.selection import get_selected_node
from .nodes import get_frame_range, get_input
from .common import (
    show_message,
    decode_compressed_json,
    encode_compressed_json,
)
from .update_menu import normalize_nodename
from .mesh_outputs import (
    create_geometry_read,
    is_geometry_read,
    is_read,
    mesh_extension,
    mesh_format,
    set_glb_timing,
)

ARRANGED_POSITION_KNOB = "comfyui_arranged_position"
DETACH_DISTANCE = 300
MAIN_READ_DETACH_DISTANCE = 200
DETACHED = "detached"


def prepare_output_path(run_node, settings, update=True, data=None):
    output_node = get_input(run_node, 0)
    if not output_node:
        return

    settings.pop("output_filepath", None)
    settings.pop("filename_prefix", None)
    settings.pop("output_format", None)
    settings.pop("output_start_frame", None)
    settings.pop("fallback_to_output", None)
    settings.pop("transfer_inputs", None)
    output_data = (data or {}).get(output_node.name(), {})
    inputs = output_data.get("inputs", {})
    format_knob = output_node.knob("format_")
    settings["output_format"] = inputs.get(
        "format", format_knob.value() if format_knob else "png"
    )

    for knob_name in ("filepath", "file_path"):
        filepath_knob = output_node.knob(knob_name + "_")
        if filepath_knob:
            filepath = inputs.get(knob_name, filepath_knob.value())
            if update and is_relative_mesh_path(filepath, settings):
                filepath = reserve_mesh_path(run_node, output_node, settings, filepath)
                filepath_knob.setValue(filepath)
                if data is not None:
                    data[output_node.name()]["inputs"][knob_name] = filepath
            settings["output_filepath"] = filepath
            fallback_knob = output_node.knob("fallback_to_output_")
            settings["fallback_to_output"] = inputs.get(
                "fallback_to_output", fallback_knob.value() if fallback_knob else False
            )
            use_transfer_output(data, output_node.name(), knob_name, settings)
            start_frame_knob = output_node.knob("start_frame_")
            start_frame = inputs.get(
                "start_frame", start_frame_knob.value() if start_frame_knob else None
            )
            if isinstance(start_frame, (int, float)):
                settings["output_start_frame"] = int(start_frame)
            return filepath

    filename_prefix_knob = output_node.knob("filename_prefix_")

    if not filename_prefix_knob:
        return

    if not update:
        settings["filename_prefix"] = filename_prefix_knob.value()
        return settings["filename_prefix"]

    prefix = filename_prefix_knob.value()
    directory, separator, filename = prefix.partition("/")
    if separator and (directory.isdigit() or re.fullmatch(r".+_gen\d+", directory)):
        prefix = filename

    new_prefix = "{}/{}".format(
        reserve_generation_directory(run_node, output_node, settings), prefix
    )
    filename_prefix_knob.setValue(new_prefix)
    if data is not None:
        data[output_node.name()]["inputs"]["filename_prefix"] = new_prefix
    settings["filename_prefix"] = new_prefix
    return new_prefix


def use_transfer_output(data, node_name, knob_name, settings):
    if not settings.get("HTTP_TRANSFER") or node_name not in (data or {}):
        return
    if mesh_format(settings):
        return
    filepath = settings["output_filepath"].strip().strip('"').replace("\\", "/")
    settings["fallback_to_output"] = True
    settings["transfer_inputs"] = {
        node_name: {
            knob_name: "/".join(filepath.split("/")[-2:]),
            "fallback_to_output": True,
        }
    }


def is_relative_mesh_path(filepath, settings):
    if not mesh_format(settings):
        return False
    filepath = os.path.expanduser(filepath.strip().strip('"'))
    return bool(filepath) and not os.path.isabs(filepath)


def reserve_mesh_path(run_node, output_node, settings, filepath):
    filepath = filepath.strip().strip('"').replace("\\", "/")
    directory, separator, filename = filepath.partition("/")
    if separator and re.fullmatch(r".+_gen\d+", directory):
        filepath = filename
    generation = reserve_generation_directory(run_node, output_node, settings)
    return "{}/{}".format(generation, filepath)


def collect_mesh_files(filename, settings):
    source_directory = os.path.dirname(filename)
    if not re.fullmatch(r".+_gen\d+", os.path.basename(source_directory)):
        return filename
    collected = get_collected_pattern(filename, settings)
    if collected == filename:
        return filename
    directory = os.path.dirname(collected)
    os.makedirs(directory, exist_ok=True)
    stem = os.path.splitext(os.path.basename(filename))[0]
    with os.scandir(source_directory) as entries:
        sources = [
            entry.path
            for entry in entries
            if entry.is_file() and os.path.splitext(entry.name)[0] == stem
        ]
    for source in sources:
        shutil.move(source, os.path.join(directory, os.path.basename(source)))
    if not os.listdir(source_directory):
        os.rmdir(source_directory)
    return collected


def reserve_generation_directory(run_node, output_node, settings):
    project_path = get_project_path()
    script_name = (
        os.path.splitext(os.path.basename(project_path))[0]
        if project_path
        else "Untitled"
    )
    owner = get_gizmo_group(run_node) or output_node.parent()
    node_name = output_node.name() if owner == nuke.root() else owner.name()
    prefix = f"{script_name}_{node_name}_gen"
    output_directory = settings["OUTPUT_DIRECTORY"]
    directories = [output_directory]
    collect_directory = get_collection_directory(settings)
    if collect_directory:
        directories.append(collect_directory)
    version = 1
    for directory in directories:
        if not os.path.isdir(directory):
            continue
        for entry in os.listdir(directory):
            suffix = entry.removeprefix(prefix)
            if entry.startswith(prefix) and suffix.isdecimal():
                version = max(version, int(suffix) + 1)
    os.makedirs(output_directory, exist_ok=True)
    while True:
        name = f"{prefix}{version:03d}"
        if any(os.path.exists(os.path.join(path, name)) for path in directories):
            version += 1
            continue
        try:
            os.mkdir(os.path.join(output_directory, name))
        except FileExistsError:
            version += 1
            continue
        return name


def set_raw_mode_for_format(read):
    filename = read.knob("file").value()
    ext = filename.split(".")[-1].lower()

    if ext == "exr":
        read.knob("raw").setValue(True)
    else:
        read.knob("raw").setValue(False)


def get_gizmo_group(run_node):
    gizmo = run_node

    while gizmo:
        gizmo = gizmo.parent()
        if not hasattr(gizmo, "knob"):
            return

        if gizmo.knob("comfyui_gizmo"):
            return gizmo


def extract_meta(data, settings, include_time=True):
    seed = denoise = -1
    lora = lora2 = ""

    for name, node in data.items():
        inputs = node["inputs"]

        if seed == -1:
            if "seed" in name.lower():
                seed = inputs.get("value", -1)

        if seed == -1:
            seed = inputs.get("noise_seed", -1)
            seed = seed if type(seed) is int else -1

        if seed == -1:
            seed = inputs.get("seed", -1)
            seed = seed if type(seed) is int else -1

        if denoise == -1:
            denoise = inputs.get("denoise", -1)

        if name in ("lora1_model", "lora2_model"):
            lora_name = inputs.get("lora_name", "").split("/")[-1].rsplit(".", 1)[0]
            lora_strength = inputs.get("strength_model", 0)
            formatted = "{}:{}".format(lora_name, lora_strength)

            if name == "lora1_model":
                lora = formatted
            elif name == "lora2_model":
                lora2 = formatted

    meta = []

    if not seed == -1:
        meta.append(("seed", seed))

    if not denoise == -1:
        meta.append(("denoise", denoise))

    if lora:
        meta.append(("lora", lora))

    if lora2:
        meta.append(("lora2", lora2))

    if include_time:
        total_time = settings["pre_inference_time"] + (
            time() - settings["inference_time"]
        )
        itime = "%02d:%02d" % divmod(int(total_time), 60)
        meta.append(("time", itime))

    return meta


def get_inference_pattern(settings, fallback=False):
    extension = settings.get("output_format", "png")
    filepath = settings.get("output_filepath")
    if filepath:
        filepath = os.path.expanduser(filepath.strip().strip('"'))
        if mesh_format(settings):
            if not os.path.isabs(filepath):
                filepath = os.path.join(settings.get("OUTPUT_DIRECTORY", ""), filepath)
            stem, suffix = os.path.splitext(filepath)
            if suffix.lower() == "." + extension.lower():
                return os.path.abspath(filepath)
            return os.path.abspath(stem + "." + extension.lower())
        filepath = os.path.abspath(filepath)
        stem, suffix = os.path.splitext(filepath)
        if suffix.lower() not in (".png", ".exr"):
            stem = filepath
        basename = re.sub(
            r"%0?(\d*)d",
            lambda match: "#" * max(1, int(match[1] or 1)),
            os.path.basename(stem),
        )
        directory = os.path.dirname(stem)
        if fallback:
            subfolder = os.path.basename(directory) or "Write"
            directory = os.path.join(settings["OUTPUT_DIRECTORY"], subfolder)
        stem = os.path.join(directory, basename)
        if "#" not in basename:
            stem += "_####"
        return f"{stem}.{extension}"

    prefix = settings.get("filename_prefix")
    if prefix:
        filename = os.path.join(settings["OUTPUT_DIRECTORY"], prefix)
        return f"{filename}_#####_.{extension}"


def get_collection_directory(settings):
    collect_directory = settings.get("COLLECT_DIRECTORY", "inferences").strip()
    if not collect_directory:
        return
    return os.path.abspath(os.path.join(get_project_directory(), collect_directory))


def get_project_directory():
    project_path = get_project_path()
    if project_path:
        return os.path.dirname(project_path)
    return QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.DesktopLocation)


def get_collected_pattern(pattern, settings):
    directory = get_collection_directory(settings)
    if not directory:
        return pattern
    prefix = settings.get("filename_prefix")
    if prefix:
        sequence_directory = os.path.dirname(prefix) or os.path.basename(prefix)
    else:
        filepath = settings["output_filepath"].strip().strip('"')
        sequence_directory = os.path.basename(os.path.dirname(filepath))
        if not sequence_directory:
            sequence_directory = get_sequence_stem(os.path.basename(pattern))
    sequence_directory = sequence_directory.replace("\\", "/").strip("/")
    sequence_directory = "/".join(
        part for part in sequence_directory.split("/") if part not in (".", "..")
    )
    return os.path.join(directory, sequence_directory, os.path.basename(pattern))


def collect_inference_file(filename, settings):
    source_pattern = re.sub(r" -?\d+--?\d+$", "", filename)
    collected_pattern = get_collected_pattern(source_pattern, settings)
    if collected_pattern == source_pattern:
        return filename
    directory = os.path.dirname(collected_pattern)
    os.makedirs(directory, exist_ok=True)
    expression = re.escape(os.path.basename(source_pattern))
    expression = re.sub(r"(?:\\#)+|%0?\d*d", lambda match: r"-?\d+", expression)
    source_directory = os.path.dirname(source_pattern)
    with os.scandir(source_directory) as entries:
        sources = [
            entry.path
            for entry in entries
            if entry.is_file() and re.fullmatch(expression, entry.name)
        ]
    task = nuke.ProgressTask("Collect from ComfyUI")
    task.setMessage("Collecting: ...")
    task.setProgress(0)
    try:
        for index, source in enumerate(sources, start=1):
            basename = os.path.basename(source)
            task.setMessage("Collecting: " + basename)
            destination = os.path.join(directory, basename)
            if os.path.abspath(source) != os.path.abspath(destination):
                shutil.move(source, destination)
            task.setProgress(int(index * 100 / len(sources)))
        task.setProgress(100)
    finally:
        del task
    output_directory = settings.get("OUTPUT_DIRECTORY") or source_directory
    if os.path.abspath(source_directory) != os.path.abspath(
        output_directory
    ) and not os.listdir(source_directory):
        os.rmdir(source_directory)
    return os.path.join(directory, os.path.basename(filename))


def find_inference_file(settings):
    pattern = get_inference_pattern(settings)
    if not pattern:
        return
    if mesh_format(settings):
        collected = get_collected_pattern(pattern, settings)
        if os.path.isfile(collected):
            return collected
        if os.path.isfile(pattern):
            return collect_mesh_files(pattern, settings)
        return None
    if settings.get("filename_prefix"):
        filename = find_pattern_file(get_collected_pattern(pattern, settings), settings)
        if filename:
            return filename
        filename = find_pattern_file(pattern, settings)
        if filename:
            return collect_inference_file(filename, settings)
        return

    filename = find_pattern_file(pattern, settings)
    if filename or not settings.get("fallback_to_output"):
        return filename
    fallback_pattern = get_inference_pattern(settings, fallback=True)
    filename = find_pattern_file(
        get_collected_pattern(fallback_pattern, settings), settings
    )
    if filename:
        return filename
    filename = find_pattern_file(fallback_pattern, settings)
    if filename:
        return collect_inference_file(filename, settings)


def find_pattern_file(pattern, settings):
    sequence_output = os.path.dirname(pattern)
    if not os.path.isdir(sequence_output):
        return

    filenames = nuke.getFileNameList(sequence_output) or []
    expression = re.escape(os.path.basename(pattern))
    expression = re.sub(r"(?:\\#)+", lambda match: r"(-?\d+|#+)", expression)
    expression += r"(?: -?\d+--?\d+)?"
    if settings.get("output_filepath"):
        filename = next(
            (
                name
                for name in filenames
                if re.fullmatch(
                    expression,
                    re.sub(r"%0?\d*d", "####", name),
                )
            ),
            None,
        )
    else:
        basename = os.path.basename(settings["filename_prefix"])
        filename = next((name for name in filenames if basename in name), None)

    if filename:
        if settings.get("output_filepath"):
            frame_range = re.search(r" -?\d+--?\d+$", filename)
            if frame_range:
                return pattern + frame_range[0]
            frame_match = re.fullmatch(expression, filename)
            if frame_match and "#" not in frame_match[1]:
                frame = frame_match[1]
                return f"{pattern} {frame}-{frame}"
            return pattern
        return os.path.join(sequence_output, filename)


def get_output_frame_range(data, settings):
    first_frame, last_frame = get_frame_range(data)
    frame_count = last_frame - first_frame + 1
    if settings.get("output_filepath"):
        first_frame = settings.get("output_start_frame", first_frame)
    else:
        first_frame = 1
    return first_frame, first_frame + frame_count - 1


def register_temporary_inference(run_node, data, settings):
    first_frame, last_frame = get_output_frame_range(data, settings)
    filename = get_inference_pattern(settings)
    if not mesh_format(settings):
        filename = "{} {}-{}".format(filename, first_frame, last_frame)
    settings["temporary_inference_filename"] = filename
    meta = list(settings.get("custom_metadata", {}).items())
    meta.extend(extract_meta(data, settings, include_time=False))
    if not settings["DISPLAY_META_IN_READ_NODE"]:
        meta = []
    inference_register(
        run_node,
        None,
        filename,
        meta,
        start_frame="" if settings.get("output_filepath") else get_frame_range(data)[0],
        frame_mode="expression" if settings.get("output_filepath") else "start at",
    )


def create_empty_read(run_node, data, settings):
    filename = get_inference_pattern(settings)
    read = create_read(run_node, data, settings, filename)

    if not read:
        return
    if mesh_format(settings):
        return read

    first_frame, last_frame = get_output_frame_range(data, settings)
    read["on_error"].setValue("black")
    read["first"].setValue(first_frame)
    read["origfirst"].setValue(first_frame)
    read["last"].setValue(last_frame)
    read["origlast"].setValue(last_frame)

    return read


def inference_register(
    run_node,
    read,
    filename,
    metadata,
    temporary_filename=None,
    start_frame=None,
    frame_mode="start at",
):
    register_knob = run_node.knob("register")
    if not register_knob:
        register_knob = nuke.String_Knob("register")
        register_knob.setFlag(nuke.INVISIBLE)
        run_node.addKnob(register_knob)

    register = decode_compressed_json(register_knob.toScript())
    inferences = register.get("inferences", [])

    filenames = [i["filename"] for i in inferences]

    if read:
        frame_knob = read.knob("frame")
        start_frame = frame_knob.value() if frame_knob else 1
        frame_mode_knob = read.knob("frame_mode")
        if frame_mode_knob:
            frame_mode = frame_mode_knob.value()

    inference = {
        "filename": filename,
        "start_frame": 1 if start_frame is None else start_frame,
        "frame_mode": frame_mode,
        "metadata": metadata,
    }
    if temporary_filename in filenames:
        temporary_index = filenames.index(temporary_filename)
        if filename in filenames:
            filename_index = filenames.index(filename)
            inferences[filename_index] = inference
            if temporary_index != filename_index:
                inferences.pop(temporary_index)
        else:
            inferences[temporary_index] = inference
    elif filename not in filenames:
        inferences.append(inference)
    else:
        return

    register["inferences"] = inferences
    register_knob.setValue(encode_compressed_json(register))


def inference_unregister(run_node, settings):
    register_knob = run_node.knob("register")
    filename = settings.get("temporary_inference_filename")
    if not register_knob or not filename:
        return

    register = decode_compressed_json(register_knob.toScript())
    register["inferences"] = [
        inference
        for inference in register.get("inferences", [])
        if inference["filename"] != filename
    ]
    register_knob.setValue(encode_compressed_json(register))


def metadata_format(meta):
    if not meta:
        return ""

    label = "<center>"
    for key, value in meta:
        label_format = (
            '<font color="black" size=1>{}:</font><font color="white" size=1> {}</>\n'
        )
        label += label_format.format(key, value)

    return label


def get_register(run_node):
    register_knob = run_node.knob("register")
    if register_knob:
        register = decode_compressed_json(register_knob.toScript())
        return register.get("inferences", [])

    return []


def relocate_registered_files(relocated_files):
    if not relocated_files:
        return

    for node in nuke.allNodes(recurseGroups=True):
        register_knob = node.knob("register")
        if not register_knob:
            continue

        register = decode_compressed_json(register_knob.toScript())
        changed = False
        for inference in register.get("inferences", []):
            filename = inference["filename"]
            match = re.search(r" -?\d+--?\d+$", filename)
            filepath = filename[: match.start()] if match else filename
            if filepath not in relocated_files:
                continue
            frame_range = match.group() if match else ""
            inference["filename"] = relocated_files[filepath] + frame_range
            changed = True

        if changed:
            register_knob.setValue(encode_compressed_json(register))


def reset_copied_register():
    node = nuke.thisNode()
    if not node or not node.knob("comfyui_gizmo"):
        return

    run_node = node.node("Run")
    if not run_node:
        return

    register_knob = run_node.knob("register")
    if not register_knob:
        return

    value = register_knob.value()
    if not value:
        return

    for other in nuke.root().nodes():
        if other is node or not other.knob("comfyui_gizmo"):
            continue

        other_run = other.node("Run")
        if not other_run:
            continue

        other_register = other_run.knob("register")
        if other_register and other_register.value() == value:
            register_knob.setValue("")
            return


def create_read(run_node, data, settings, filename, already_exists=False):
    if not filename:
        return

    [n.setSelected(False) for n in nuke.selectedNodes()]

    main_node = get_gizmo_group(run_node)
    if not main_node:
        main_node = run_node

    detach_far_main_read(main_node)
    if not already_exists:
        backup_previous_generation(run_node)

    meta = []
    if data and not already_exists:
        meta = list(settings.get("custom_metadata", {}).items())
        meta.extend(extract_meta(data, settings))

    main_node.parent().begin()

    fullname = "{}Read".format(main_node.fullName())
    name = "{}Read".format(main_node.name())
    ext = filename.split(".")[-1].split(" ")[0].lower()

    read = nuke.toNode(fullname)

    if ext in ["jpg", "exr", "tiff", "png"]:
        if not read:
            read = nuke.createNode("Read", inpanel=False)

        read.knob("file").fromUserText(filename)
        if settings.get("output_filepath"):
            read.knob("frame_mode").setValue("expression")
            read.knob("frame").setValue("")
        else:
            read.knob("frame_mode").setValue("start at")
            read.knob("frame").setValue(str(get_frame_range(data)[0]))
        read.knob("auto_alpha").setValue(True)

        set_raw_mode_for_format(read)

    elif mesh_extension(filename):
        if not read:
            read = create_geometry_read(ext)

        read.knob("file").setValue(filename)
        read.setInput(0, None)
        if ext == "glb":
            set_glb_timing(read, get_frame_range(data)[0] if data else None)

    else:
        return

    read.setName(name)
    read.setXYpos(main_node.xpos(), main_node.ypos() + 35)
    read.knob("tile_color").setValue(main_node.knob("tile_color").value())

    if not settings["DISPLAY_META_IN_READ_NODE"]:
        meta = []

    if not already_exists:
        label = metadata_format(meta)
        read.knob("label").setValue(label)

    comfyui_gizmo = (
        run_node.parent() if run_node.parent().knob("comfyui_gizmo") else run_node
    )

    if comfyui_gizmo.knob("comfyui_gizmo") is not None:
        source = read.knobs().get("comfyui_source")
        if source is not None or settings.get("LINK_DEPENDENCY_SOURCE", False):
            if source is None:
                source = nuke.Link_Knob("comfyui_source")
                source.setFlag(nuke.INVISIBLE)
                read.addKnob(source)
            source.makeLink(comfyui_gizmo.fullName(), "comfyui_gizmo")

    for i, onode in get_output_connections(comfyui_gizmo):
        onode.setInput(i, read)

    inference_register(
        run_node,
        read,
        filename,
        meta,
        temporary_filename=settings.get("temporary_inference_filename"),
    )
    return read


def backup_previous_generation(run_node=None):
    if not run_node:
        run_node = nuke.thisNode()

    if not get_register(run_node):
        return

    main_node = get_gizmo_group(run_node)
    if not main_node:
        main_node = run_node

    main_node.parent().begin()

    read = nuke.toNode(main_node.fullName() + "Read")
    if not read:
        return

    is_geo = is_geometry_read(read)

    if is_geo:
        filename = read.knob("file").value()
    else:
        filename = "{} {}-{}".format(
            read.knob("file").value(),
            read.knob("first").value(),
            read.knob("last").value(),
        )

    if is_geo:
        new_read = create_geometry_read(mesh_extension(filename), read.Class())
        new_read.knob("file").setValue(filename)
        for name in ("first_frame", "fps"):
            if read.knob(name) is not None:
                new_read[name].setValue(read[name].value())
    else:
        new_read = nuke.createNode("Read", inpanel=False)
        new_read.knob("file").fromUserText(filename)
        new_read.knob("frame_mode").setValue(read.knob("frame_mode").value())
        new_read.knob("frame").setValue(read.knob("frame").value())
        new_read.knob("auto_alpha").setValue(True)
        new_read.knob("premultiplied").setValue(read.knob("premultiplied").value())
        set_raw_mode_for_format(new_read)

    name = f"{main_node.name()}Backup"
    name = normalize_nodename(name)
    new_read.setName(name)
    new_read.knob("label").setValue(read.knob("label").value())

    arrange_related_reads(main_node)


def get_inference_stem(filename):
    basename = os.path.basename(filename)
    generations = list(re.finditer(r"(?:^|_)gen\d+(?=[_.]|$)", basename))
    if not generations:
        return get_sequence_stem(filename, True)
    stem = basename[: generations[-1].end()]
    return os.path.join(os.path.dirname(filename), stem)


def filename_matching(filename, filenames=[]):
    filename_no_padding = get_inference_stem(filename)
    if any(get_inference_stem(f) == filename_no_padding for f in filenames):
        return True


def get_related_reads(main_node):
    from .batch_execution import get_run

    run_node = get_run(main_node)
    filenames = [f["filename"] for f in get_register(run_node)]

    generation_order = {
        get_inference_stem(filename): index for index, filename in enumerate(filenames)
    }
    backup_reads = []
    restore_reads = []

    for n in nuke.allNodes():
        if not is_read(n):
            continue

        if not filename_matching(n["file"].value(), filenames):
            continue

        if n.name().startswith(main_node.name() + "Backup"):
            backup_reads.append(n)

        if n.name().startswith(main_node.name() + "Restored"):
            restore_reads.append(n)

    for reads in (backup_reads, restore_reads):
        reads.sort(
            key=lambda n: generation_order[get_inference_stem(n["file"].value())],
            reverse=True,
        )

    return backup_reads + restore_reads


def detach_far_main_read(main_node):
    read = nuke.toNode(main_node.fullName() + "Read")
    if not read:
        return

    dx = read.xpos() - main_node.xpos()
    dy = read.ypos() - main_node.ypos()
    if math.hypot(dx, dy) <= MAIN_READ_DETACH_DISTANCE:
        return

    read.setName(normalize_nodename(f"{main_node.name()}Backup"))
    read.knob("tile_color").setValue(0)
    mark_arranged_position(read)
    read.knob(ARRANGED_POSITION_KNOB).setValue(DETACHED)


def is_near(read, position):
    x, y = position
    return math.hypot(read.xpos() - x, read.ypos() - y) <= DETACH_DISTANCE


def stays_in_grid(read, slots):
    knob = read.knob(ARRANGED_POSITION_KNOB)
    if not knob or not knob.value():
        return True
    if any(is_near(read, slot) for slot in slots):
        return True
    if knob.value() == DETACHED:
        return False

    x, y = (int(value) for value in knob.value().split(","))
    return is_near(read, (x, y))


def mark_arranged_position(read):
    knob = read.knob(ARRANGED_POSITION_KNOB)
    if not knob:
        knob = nuke.String_Knob(ARRANGED_POSITION_KNOB)
        knob.setFlag(nuke.INVISIBLE)
        read.addKnob(knob)
    knob.setValue(f"{read.xpos()},{read.ypos()}")


def arrange_related_reads(main_node):
    candidates = get_related_reads(main_node)
    if not candidates:
        return

    tallest = max(candidates, key=lambda n: n.screenHeight())
    offset_y = 20 + tallest.screenHeight()
    slots = get_grid_slots(main_node, len(candidates), offset_y)
    reads = [n for n in candidates if stays_in_grid(n, slots)]

    for read, (x, y) in zip(reads, slots):
        read.setXYpos(x, y)
        mark_arranged_position(read)


def get_grid_slots(main_node, count, offset_y):
    xpos = main_node.xpos() + 150
    ypos = main_node.ypos() + 35
    offset_x = 100
    per_row = 10
    return [
        (xpos + i % per_row * offset_x, ypos + i // per_row * offset_y)
        for i in range(count)
    ]


def restore_run_generations():
    from .batch_execution import get_run

    node = get_selected_node()
    if not node:
        return

    run_node = get_run(node)
    register = get_register(run_node)

    if not register:
        show_message("There are no generations before!")
        return

    main_node = get_gizmo_group(run_node)
    if not main_node:
        main_node = run_node

    main_node.parent().begin()
    message = ""
    missing = []

    read = nuke.toNode(main_node.name() + "Read")
    main_filename = read["file"].value() if read else ""

    related_filenames = [n["file"].value() for n in get_related_reads(main_node)]

    for r in register:
        filename = r["filename"]

        filepath = re.sub(r" -?\d+--?\d+$", "", filename)
        if re.search(r"#+|%0?\d*d", os.path.basename(filepath)):
            filename = find_inference_file(
                {
                    "output_filepath": filepath,
                    "output_format": os.path.splitext(filepath)[1][1:],
                }
            )
        elif not os.path.isfile(filepath):
            filename = None

        if not filename:
            missing.append(r["filename"])
            continue

        if filename_matching(filename, [main_filename] + related_filenames):
            continue

        name = f"{main_node.name()}Restored"
        read = nuke.createNode("Read", inpanel=False)
        read.setName(name)

        read.knob("file").fromUserText(filename)
        read.knob("frame_mode").setValue(r.get("frame_mode", "start at"))
        read.knob("frame").setValue(str(r["start_frame"]))
        read.knob("auto_alpha").setValue(True)

        label = metadata_format(r["metadata"])
        read.knob("label").setValue(label)

        set_raw_mode_for_format(read)

        hue, saturation, value = get_tile_color_hsv(main_node)
        if value > 0:
            set_tile_color_hsv(read, [hue, saturation / 2, value])

        message += f"{read['file'].value()}\n"

    if not message and not missing:
        show_message("Nothing to restore!")
        return

    arrange_related_reads(main_node)

    if message:
        message = f"<font color=#6cb56b>Restored:</font>\n{message}"

    if missing:
        message += "\n<font color=red>Missing:</font>\n"
        for f in missing:
            fname = f.rsplit(" ", 1)[0]
            message += f"<font color=red>{fname}</font>\n"

    show_message(message)
