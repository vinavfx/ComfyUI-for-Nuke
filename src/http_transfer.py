# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import os
from concurrent.futures import ThreadPoolExecutor, as_completed

import nuke  # type: ignore
import requests

from .connection import GET

TRANSFER_WORKERS = 8
REQUEST_TIMEOUT = 300
CHUNK_SIZE = 1024 * 1024


def upload_file(subfolder, filepath, settings):
    url = "{}/upload/image".format(settings["URL"][0])
    data = {"subfolder": subfolder, "type": "input", "overwrite": "true"}
    with open(filepath, "rb") as file:
        files = {"image": (os.path.basename(filepath), file)}
        response = requests.post(url, data=data, files=files, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()


def download_file(subfolder, filename, settings):
    url = "{}/view".format(settings["URL"][0])
    params = {"filename": filename, "subfolder": subfolder, "type": "output"}
    destination = os.path.join(settings["OUTPUT_DIRECTORY"], subfolder, filename)
    temporary = destination + ".part"
    with requests.get(url, params=params, stream=True, timeout=REQUEST_TIMEOUT) as r:
        if r.status_code == 404:
            return
        r.raise_for_status()
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with open(temporary, "wb") as file:
            for chunk in r.iter_content(CHUNK_SIZE):
                file.write(chunk)
    os.replace(temporary, destination)


def run_transfers(title, items, transfer):
    task = nuke.ProgressTask(title) if nuke.GUI else None
    try:
        with ThreadPoolExecutor(max_workers=TRANSFER_WORKERS) as executor:
            futures = {executor.submit(transfer, *item): item for item in items}
            for index, future in enumerate(as_completed(futures), start=1):
                future.result()
                message = "{}: {}".format(title, os.path.basename(futures[future][1]))
                progress = int(index * 100 / len(items))
                if task is None:
                    print("{} : {}%".format(message, progress))
                    continue
                if task.isCancelled():
                    for pending in futures:
                        pending.cancel()
                    raise RuntimeError(title + " cancelled")
                task.setMessage(message)
                task.setProgress(progress)
    finally:
        del task


def upload_directory(directory, subfolder, settings):
    items = [
        (subfolder, os.path.join(directory, name), settings)
        for name in sorted(os.listdir(directory))
    ]
    run_transfers("Uploading to ComfyUI", items, upload_file)


def get_history_files(prompt_id, settings):
    history = GET("history/{}".format(prompt_id), settings, warning=False) or {}
    outputs = history.get(prompt_id, {}).get("outputs", {})
    files = []
    for output in outputs.values():
        for values in output.values():
            if not isinstance(values, list):
                continue
            for value in values:
                if not isinstance(value, dict) or value.get("type") != "output":
                    continue
                if value.get("filename"):
                    files.append((value.get("subfolder", ""), value["filename"]))
    return files


def get_mesh_files(settings):
    filepath = settings.get("output_filepath", "").strip().strip('"')
    if settings.get("output_format", "").lower() != "obj" or not filepath:
        return []
    filepath = os.path.expanduser(filepath).replace("\\", "/")
    if os.path.isabs(filepath):
        return []
    subfolder, name = os.path.split(os.path.splitext(filepath)[0])
    return [(subfolder, name + extension) for extension in (".obj", ".mtl", ".png")]


def download_outputs(prompt_id, settings):
    if not prompt_id:
        return "The ComfyUI prompt id is unknown; outputs cannot be downloaded."

    files = get_history_files(prompt_id, settings) + get_mesh_files(settings)
    items = [
        (subfolder, filename, settings) for subfolder, filename in dict.fromkeys(files)
    ]
    if not items:
        return ""

    try:
        run_transfers("Downloading from ComfyUI", items, download_file)
    except Exception as error:
        return "Error downloading ComfyUI outputs: {}".format(error)
    return ""
