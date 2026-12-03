# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import os
import time

import requests

from ..settings import MODELS_DIRECTORY
from .http_transfer import REQUEST_TIMEOUT, task_report

UPLOAD_CHUNK_SIZE = 64 * 1024 * 1024
BUSY_POLL_SECONDS = 3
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


def collect_strings(value, strings):
    if isinstance(value, str):
        strings.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            collect_strings(item, strings)
    elif isinstance(value, list):
        for item in value:
            collect_strings(item, strings)


def find_local_models(data):
    strings = set()
    collect_strings(data, strings)
    names = sorted(
        name
        for name in strings
        if name.lower().endswith(MODEL_EXTENSIONS) and not os.path.isabs(name)
    )

    models = {}
    for folder in sorted(os.listdir(MODELS_DIRECTORY)):
        for name in names:
            path = os.path.join(MODELS_DIRECTORY, folder, name)
            if not os.path.isfile(path) or not os.path.getsize(path):
                continue
            model = {"folder": folder, "name": name, "size": os.path.getsize(path)}
            models.setdefault(os.path.realpath(path), model)
    return models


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


def upload_chunk(url, file, model, offset):
    file.seek(offset)
    response = requests.post(
        url + "/upload",
        params=dict(model, offset=offset),
        data=file.read(UPLOAD_CHUNK_SIZE),
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code != 409:
        response.raise_for_status()
    return response.json()


def upload_model(url, path, model, state, report):
    with open(path, "rb") as file:
        while not state["complete"]:
            if state["busy"]:
                time.sleep(BUSY_POLL_SECONDS)
                state = get_states(url, [model])[0]
            else:
                state = upload_chunk(url, file, model, state["offset"])
            progress = int(state["offset"] * 100 / model["size"])
            if not report(model["name"], progress):
                raise RuntimeError("Model upload cancelled")


def upload_models(data, settings):
    if not MODELS_DIRECTORY or not os.path.isdir(MODELS_DIRECTORY):
        return

    models = find_local_models(data)
    if not models:
        return

    url = "{}/comfyui_nuke/models".format(settings["URL"][0])
    states = get_states(url, list(models.values()))
    if states is None:
        return

    report = None
    for (path, model), state in zip(models.items(), states):
        if state["complete"]:
            continue
        report = report or task_report("Uploading model to ComfyUI")
        upload_model(url, path, model, state, report)
