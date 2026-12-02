# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import nuke  # type: ignore
import json
import os
import hashlib
import bz2
import base64
from ..settings import (
    COLLECT_DIRECTORY,
    DISPLAY_META_IN_READ_NODE,
    HTTP_TRANSFER_URLS,
    INPUT_DIRECTORY,
    OUTPUT_DIRECTORY,
    TRANSFER_DIRECTORY,
    UPDATE_MENU_AT_START,
    URL,
)
from ..nuke_util.graph import get_upstream_nodes
from ..nuke_util.paths import get_project_path
from ..nuke_util.pyside import QtCore
from ..nuke_util.python_util import read_json_file, write_json_file
import threading
from time import monotonic, sleep
from tempfile import gettempdir

image_inputs = []
mask_inputs = []
updated_inputs = False
AUTOGROW_INPUT_COUNT = 3
object_info = None
scan_thread_state = threading.local()
startup_scan_finished = threading.Event()
startup_scan_succeeded = False
gui_lock = threading.Lock()
gui_disabled_requests = 0
COMFYUI_LOAD_TIMEOUT = 120
COMFYUI_LOAD_INTERVAL = 0.1


def disable_gui():
    global gui_disabled_requests
    with gui_lock:
        gui_disabled_requests += 1


def enable_gui():
    global gui_disabled_requests
    with gui_lock:
        gui_disabled_requests -= 1


def gui_available():
    with gui_lock:
        return nuke.GUI and not gui_disabled_requests


def init_scan_thread(force_scan=False):
    scan_thread_state.gui = threading.current_thread().name == "MainThread"
    return scan_comfyui(force_scan)


def init_startup_scan():
    global startup_scan_succeeded
    try:
        startup_scan_succeeded = init_scan_thread()
    finally:
        startup_scan_finished.set()


def wait_for_startup_scan():
    startup_scan_finished.wait()
    return startup_scan_succeeded


def scan_comfyui(force_scan):
    from .connection import GET, get_hostname_from_url
    from .queue_manager import resolve_submission_target

    global object_info
    settings = get_settings()
    settings = resolve_submission_target(settings, 10)
    if not settings:
        object_info = None
        show_message("Could not load ComfyUI object_info.")
        return False

    server_url = settings["URL"][0]
    server_key = hashlib.sha256(server_url.encode("utf-8")).hexdigest()
    cache_path = os.path.join(
        gettempdir(), f"comfyui2nuke_object_info_{server_key}.json"
    )
    server_hostname = get_hostname_from_url(server_url)
    loaded_message = f"ComfyUI loaded successfully from {server_hostname}."

    if not force_scan and os.path.exists(cache_path):
        try:
            object_info = read_json_file(cache_path)
            show_message(loaded_message)
            return True
        except (OSError, TypeError, json.JSONDecodeError):
            pass

    object_info = GET("object_info", settings, timeout=120)

    if object_info:
        try:
            write_json_file(cache_path, object_info)
        except OSError:
            pass
        show_message(loaded_message)
    else:
        show_message("Could not load ComfyUI object_info.")

    return bool(object_info)


def force_comfyui_scan():
    threading.Thread(target=init_scan_thread, args=(True,), daemon=True).start()


def get_object_info():
    if object_info is None:
        message = (
            "ComfyUI did not load correctly. Would you like to force a ComfyUI scan?"
        )
        if gui_available():
            scan = execute_in_main_thread(nuke.ask, (message,))
            if scan:
                force_comfyui_scan()
        else:
            show_message(message)
    return object_info


def show_message(msg):
    if gui_available() and getattr(scan_thread_state, "gui", True):
        execute_in_main_thread(nuke.message, (msg,))
    else:
        execute_in_main_thread(print, (msg,))


def execute_in_main_thread(func, args=(), kwargs=None):
    if kwargs is None:
        kwargs = {}

    if nuke.GUI and not threading.current_thread().name == "MainThread":
        return nuke.executeInMainThread(func, args=args, kwargs=kwargs)

    return func(*args, **kwargs)


def close_waiting_progress(progress):
    if progress:
        del progress[0]


def comfyui_load_timed_out(progress):
    close_waiting_progress(progress)
    get_object_info()


def start_after_comfyui(callback, progress):
    close_waiting_progress(progress)
    callback()


def wait_for_comfyui_load(callback, progress):
    started_at = monotonic()
    while object_info is None:
        if nuke.executeInMainThreadWithResult(progress[0].isCancelled):
            execute_in_main_thread(close_waiting_progress, (progress,))
            return

        elapsed = monotonic() - started_at
        if elapsed >= COMFYUI_LOAD_TIMEOUT:
            execute_in_main_thread(comfyui_load_timed_out, (progress,))
            return

        sleep(COMFYUI_LOAD_INTERVAL)

    execute_in_main_thread(start_after_comfyui, (callback, progress))


def wait_for_comfyui(callback):
    if object_info is not None:
        return False

    threading.Thread(target=init_scan_thread, daemon=True).start()

    progress = [nuke.ProgressTask("Waiting for ComfyUI")]
    progress[0].setMessage("Waiting for ComfyUI to load...")
    progress[0].setProgress(0)
    threading.Thread(
        target=wait_for_comfyui_load,
        args=(callback, progress),
        daemon=True,
    ).start()
    return True


def get_autogrow_names(template):
    names = template.get("names")
    if names is not None:
        return names[:AUTOGROW_INPUT_COUNT]

    prefix = template.get("prefix", "")
    return ["{}{}".format(prefix, index) for index in range(AUTOGROW_INPUT_COUNT)]


def normalize_matchtypes(data):
    return json.loads(json.dumps(data).replace('"COMFY_MATCHTYPE_V3"', '"*"'))


def update_images_and_mask_inputs():
    global updated_inputs

    if updated_inputs:
        return True

    info = get_object_info()
    if not info:
        return False

    for data in info.values():
        input_data = normalize_matchtypes(data)["input"]
        required = input_data.get("required", {})
        optional = input_data.get("optional", {})

        for name, value in list(required.items()) + list(optional.items()):
            class_type = value[0]

            if class_type in ["*", "IMAGE"]:
                if name not in image_inputs:
                    image_inputs.append(name)

            if class_type in ["*", "MASK"]:
                if name not in mask_inputs:
                    mask_inputs.append(name)

            if class_type != "COMFY_AUTOGROW_V3":
                continue

            template = value[1].get("template", {})
            template_input = template.get("input", {})
            for group in ("required", "optional"):
                for template_value in template_input.get(group, {}).values():
                    template_class = template_value[0]
                    for input_suffix in get_autogrow_names(template):
                        input_name = "{}.{}".format(name, input_suffix)
                        if template_class in ["*", "IMAGE"]:
                            if input_name not in image_inputs:
                                image_inputs.append(input_name)
                        if template_class in ["*", "MASK"]:
                            if input_name not in mask_inputs:
                                mask_inputs.append(input_name)

    updated_inputs = True
    return True


def encode_compressed_json(data):
    json_bytes = json.dumps(data, separators=(",", ":")).encode("utf-8")
    compressed_bytes = bz2.compress(json_bytes, compresslevel=9)
    return base64.b85encode(compressed_bytes).decode("utf-8")


def decode_compressed_json(data):
    try:
        compressed_bytes = base64.b85decode(data.encode("utf-8"))
        json_bytes = bz2.decompress(compressed_bytes)
        return json.loads(json_bytes.decode("utf-8"))
    except Exception:
        return {}


def get_name_code(name, length=15):
    h = hashlib.md5(name.encode("utf-8")).hexdigest()
    num = int(h, 16)
    code = str(num % (10**length)).zfill(length)
    return code


def override_settings(run_node, settings):
    override_node = None
    for n in get_upstream_nodes(
        run_node, ignore_disabled=True, continue_at_up_level=True, active_switch=True
    ):
        if n.knob("override_settings"):
            override_node = n
            break

    if override_node and override_node.knob("override_settings"):

        def override(key):
            knob = override_node.knob(key)
            if knob:
                settings[key.upper()] = override_node.knob(key).value()

        override("url")
        override("background_submit")
        override("display_meta_in_read_node")

    settings["URL"] = normalize_urls(settings["URL"])


def normalize_urls(url, protocol=True):
    if isinstance(url, list):
        urls = url
    elif not isinstance(url, str):
        urls = []
    else:
        try:
            parsed_urls = json.loads(url)
        except (TypeError, ValueError):
            urls = url.split(",")
        else:
            urls = parsed_urls if isinstance(parsed_urls, list) else [parsed_urls]

    result = []
    seen_urls = set()
    for value in urls:
        if not isinstance(value, str):
            continue

        value = value.strip().strip("\"'")
        if not value:
            continue

        if "://" not in value:
            value = "http://{}".format(value)

        protocol_name, address = value.split("://", 1)
        host, separator, path = address.partition("/")
        if host.count(":") > 1 and not host.startswith("["):
            host = "[{}]".format(host)
        if not host.rsplit(":", 1)[-1].isdigit():
            host += ":8188"

        value = "{}://{}{}{}".format(protocol_name, host, separator, path)
        if value in seen_urls:
            continue

        seen_urls.add(value)
        result.append(value if protocol else value.split("://", 1)[1])

    return result


def get_project_directory():
    project_path = get_project_path()
    if project_path:
        return os.path.dirname(project_path)
    return QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.DesktopLocation)


def apply_transfer_mode(settings):
    url = normalize_urls(settings["URL"][:1])
    transfer = bool(url) and url[0] in normalize_urls(HTTP_TRANSFER_URLS)
    settings["HTTP_TRANSFER"] = transfer
    if not transfer:
        settings["INPUT_DIRECTORY"] = INPUT_DIRECTORY
        settings["OUTPUT_DIRECTORY"] = OUTPUT_DIRECTORY
        return

    directory = os.path.join(get_project_directory(), TRANSFER_DIRECTORY)
    directory = os.path.abspath(directory)
    settings["INPUT_DIRECTORY"] = os.path.join(directory, "input")
    settings["OUTPUT_DIRECTORY"] = os.path.join(directory, "output")


def get_settings(run_node=None):
    settings = {
        "URL": URL,
        "OUTPUT_DIRECTORY": OUTPUT_DIRECTORY,
        "COLLECT_DIRECTORY": COLLECT_DIRECTORY,
        "INPUT_DIRECTORY": INPUT_DIRECTORY,
        "HTTP_TRANSFER": False,
        "UPDATE_MENU_AT_START": UPDATE_MENU_AT_START,
        "DISPLAY_META_IN_READ_NODE": DISPLAY_META_IN_READ_NODE,
        "BACKGROUND_SUBMIT": False,
    }

    override_settings(run_node, settings)
    return settings
