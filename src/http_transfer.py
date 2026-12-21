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
from .mesh_outputs import MESH_FILES, mesh_format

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


def run_transfers(items, transfer, report):
    with ThreadPoolExecutor(max_workers=TRANSFER_WORKERS) as executor:
        futures = {executor.submit(transfer, *item): item for item in items}
        for index, future in enumerate(as_completed(futures), start=1):
            future.result()
            filename = os.path.basename(futures[future][1])
            if not report(filename, int(index * 100 / len(items))):
                for pending in futures:
                    pending.cancel()
                raise RuntimeError("Transfer cancelled")


def task_report(title):
    task = nuke.ProgressTask(title) if nuke.GUI else None

    def report(filename, progress):
        message = "{}: {}".format(title, filename)
        if task is None:
            print("{} : {}%".format(message, progress))
            return True
        if task.isCancelled():
            return False
        task.setMessage(message)
        task.setProgress(progress)
        return True

    return report


def upload_directory(directory, subfolder, settings):
    items = [
        (subfolder, os.path.join(directory, name), settings)
        for name in sorted(os.listdir(directory))
    ]
    run_transfers(items, upload_file, task_report("Uploading to ComfyUI"))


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
    output_format = mesh_format(settings)
    if not output_format or not filepath:
        return []
    filepath = os.path.expanduser(filepath).replace("\\", "/")
    if os.path.isabs(filepath):
        return []
    subfolder, name = os.path.split(os.path.splitext(filepath)[0])
    return [(subfolder, name + extension) for extension in MESH_FILES[output_format]]


def download_outputs(prompt_id, settings, report):
    if not prompt_id:
        return "The ComfyUI prompt id is unknown; outputs cannot be downloaded."

    files = get_history_files(prompt_id, settings) + get_mesh_files(settings)
    items = [
        (subfolder, filename, settings) for subfolder, filename in dict.fromkeys(files)
    ]
    if not items:
        return ""

    try:
        run_transfers(items, download_file, report)
    except Exception as error:
        return "Error downloading ComfyUI outputs: {}".format(error)
    return ""
