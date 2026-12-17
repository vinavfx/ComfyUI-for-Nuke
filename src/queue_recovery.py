import threading
from time import time

import nuke  # type: ignore

from .batch_execution import get_run, inference_end
from .common import (
    execute_in_main_thread,
    get_settings,
    show_message,
    wait_for_startup_scan,
)
from .comfy_job import ComfyJob
from .connection import get_hostname_from_url
from .nodes import get_input
from .queue_manager import get_project_jobs
from ..nuke_util.paths import get_project_name

active_recoveries = set()


def get_recovery_run_node(job):
    recovery_data = job["extra_data"].get("comfyui2nuke", {})
    run_node = nuke.toNode(recovery_data.get("run_node", ""))
    if run_node:
        return run_node

    prompt = job["prompt"]
    for node in nuke.allNodes(recurseGroups=True):
        if not node.knob("run"):
            continue

        run_node = get_run(node)
        output_node = get_input(run_node, 0)
        if output_node and output_node.name() in prompt:
            return run_node


def get_recovery_settings(job, run_node):
    recovery_data = job["extra_data"].get("comfyui2nuke", {})
    settings = get_settings(run_node)
    settings.update(recovery_data.get("settings", {}))
    settings["URL"] = [job["url"]]
    settings["pre_inference_time"] = settings.get("pre_inference_time", 0)
    settings["inference_time"] = time()

    output_node = get_input(run_node, 0)
    if output_node:
        node_data = job["prompt"].get(output_node.name(), {})
        inputs = node_data.get("inputs", {})
        settings.pop("output_filepath", None)
        settings.pop("filename_prefix", None)
        settings["output_format"] = inputs.get("format", "png")
        settings["fallback_to_output"] = inputs.get("fallback_to_output", False)
        if "start_frame" in inputs:
            settings["output_start_frame"] = inputs["start_frame"]
        for key in ("filepath", "file_path", "filename_prefix"):
            if inputs.get(key):
                setting_key = (
                    "filename_prefix" if key == "filename_prefix" else "output_filepath"
                )
                settings[setting_key] = inputs[key]
                if setting_key == "output_filepath" and settings.get("transfer_inputs"):
                    settings[setting_key] = recovery_data["settings"][setting_key]
                return settings

    return settings


class RecoveryJob(ComfyJob):
    def __init__(self, job, run_node):
        settings = get_recovery_settings(job, run_node)
        super().__init__(
            run_node,
            settings,
            client_id=job["client_id"],
            prompt_id=job["prompt_id"],
        )
        self.job = job
        self.data = job["prompt"]
        self.recovery_key = (job["url"], job["prompt_id"])

    def format_connection_error(self, error):
        return "Error restoring ComfyUI progress: {}".format(error)

    def cleanup(self):
        active_recoveries.discard(self.recovery_key)

    def finish(self):
        if not self.node_outputs:
            self.collect_history_outputs()
        super().finish()

    def finish_succeeded(self, read):
        if not read:
            return

        inference_end(read, self.run_node)

    def start(self):
        active_recoveries.add(self.recovery_key)
        message = "Restored {} job ({})".format(
            self.job["status"],
            get_hostname_from_url(self.job["url"]),
        )
        self.set_progress(0, message, include_ip=False)
        self.start_monitor()
        return True


def restore_job_progress(job, run_node):
    recovery_key = (job["url"], job["prompt_id"])
    if recovery_key in active_recoveries:
        return False

    recovery = RecoveryJob(job, run_node)
    return recovery.start()


def start_queue_recovery():
    project_name = get_project_name().replace(" ", "-")
    settings = get_settings()
    threading.Thread(
        target=restore_queue_progress_after_startup_scan,
        args=(project_name, settings),
        daemon=True,
    ).start()


def restore_queue_progress_after_startup_scan(project_name, settings):
    if not wait_for_startup_scan():
        return

    jobs = get_project_jobs(project_name, settings)
    execute_in_main_thread(
        restore_project_jobs_progress,
        (jobs, project_name),
    )


def restore_project_jobs_progress(jobs, project_name):
    current_project = get_project_name().replace(" ", "-")
    if current_project != project_name:
        return

    restore_jobs_progress(jobs, False)


def restore_queue_progress():
    restore_jobs_progress(get_project_jobs(), True)


def restore_jobs_progress(jobs, show_empty_message):
    if not jobs:
        if show_empty_message:
            show_message("No queued ComfyUI jobs match the current Nuke project.")
        return

    restored = 0
    missing_nodes = []
    for job in jobs:
        run_node = get_recovery_run_node(job)
        if not run_node:
            missing_nodes.append(job["client_id"])
            continue
        if restore_job_progress(job, run_node):
            restored += 1

    message = "Restored progress for {} ComfyUI job(s).".format(restored)
    if missing_nodes:
        message += "\n\nRun node not found for:\n{}".format("\n".join(missing_nodes))
    show_message(message)
