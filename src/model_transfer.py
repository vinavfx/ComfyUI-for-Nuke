# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import json
import os
import struct
import time

import requests

from ..settings import MODELS_DIRECTORY
from .http_transfer import REQUEST_TIMEOUT

UPLOAD_CHUNK_SIZE = 64 * 1024 * 1024
BUSY_POLL_SECONDS = 3
STREAM_SIZE = 1024 * 1024
CANCEL_POLL_SECONDS = 0.1
MODEL_EXTENSIONS = (
    ".safetensors",
    ".sft",
    ".gguf",
    ".ckpt",
    ".pt",
    ".pt2",
    ".pth",
    ".bin",
    ".onnx",
)


class UploadCancelled(Exception):
    pass


def collect_strings(value, strings):
    if isinstance(value, str):
        strings.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            collect_strings(item, strings)
    elif isinstance(value, list):
        for item in value:
            collect_strings(item, strings)


def find_local_models(data, directory):
    strings = set()
    collect_strings(data, strings)
    names = sorted(
        name
        for name in strings
        if name.lower().endswith(MODEL_EXTENSIONS) and not os.path.isabs(name)
    )

    models = {}
    for folder in sorted(os.listdir(directory)):
        for name in names:
            path = os.path.join(directory, folder, name)
            if not os.path.isfile(path) or not os.path.getsize(path):
                continue
            model = {"folder": folder, "name": name, "size": os.path.getsize(path)}
            models.setdefault(os.path.realpath(path), model)
    return models


def find_safetensors_error(path):
    size = os.path.getsize(path)
    try:
        with open(path, "rb") as file:
            header_size = struct.unpack("<Q", file.read(8))[0]
            if header_size > size - 8:
                return "Truncated safetensors header: {}".format(path)
            header = json.loads(file.read(header_size))
        data_size = max(
            (
                tensor["data_offsets"][1]
                for name, tensor in header.items()
                if name != "__metadata__"
            ),
            default=0,
        )
    except Exception as error:
        return "Invalid safetensors file: {}\n{}".format(path, error)

    if 8 + header_size + data_size != size:
        return "Truncated safetensors file: {}".format(path)
    return ""


def check_origin_models(data):
    if not MODELS_DIRECTORY or not os.path.isdir(MODELS_DIRECTORY):
        return [], ""

    models = find_local_models(data, MODELS_DIRECTORY)
    for path in models:
        if not path.lower().endswith(".safetensors"):
            continue
        error = find_safetensors_error(path)
        if error:
            return [], error
    return sorted({model["name"] for model in models.values()}), ""


def get_states(url, models):
    response = requests.post(
        url + "/status",
        json={"models": models},
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code in (404, 405):
        return None
    response.raise_for_status()
    return response.json()["models"]


def read_chunk(file, model, offset, report):
    remaining = UPLOAD_CHUNK_SIZE
    while remaining > 0:
        if not report(model["name"], int(offset * 100 / model["size"])):
            raise UploadCancelled()
        data = file.read(min(STREAM_SIZE, remaining))
        if not data:
            return
        remaining -= len(data)
        offset += len(data)
        yield data


def upload_chunk(url, file, model, offset, report):
    file.seek(offset)
    response = requests.post(
        url + "/upload",
        params=dict(model, offset=offset),
        data=read_chunk(file, model, offset, report),
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code != 409:
        response.raise_for_status()
    return response.json()


def wait_while_busy(url, model, offset, report):
    deadline = time.time() + BUSY_POLL_SECONDS
    while time.time() < deadline:
        if not report(model["name"], int(offset * 100 / model["size"])):
            raise UploadCancelled()
        time.sleep(CANCEL_POLL_SECONDS)
    states = get_states(url, [model])
    if not states:
        raise RuntimeError("Model transfer is unavailable")
    return states[0]


def upload_model(url, path, model, state, report):
    with open(path, "rb") as file:
        while not state["complete"]:
            if state["busy"]:
                state = wait_while_busy(url, model, state["offset"], report)
            else:
                state = upload_chunk(url, file, model, state["offset"], report)


def upload_models(data, settings, report):
    if not MODELS_DIRECTORY or not os.path.isdir(MODELS_DIRECTORY):
        return True

    models = find_local_models(data, MODELS_DIRECTORY)
    if not models:
        return True

    url = "{}/comfyui_nuke/models".format(settings["URL"][0])
    states = get_states(url, list(models.values()))
    if states is None:
        return True

    try:
        for (path, model), state in zip(models.items(), states):
            upload_model(url, path, model, state, report)
    except UploadCancelled:
        return False
    return True
