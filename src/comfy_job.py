import copy
import json
import textwrap
import threading
import traceback
import weakref
from time import time

import nuke  # type: ignore
import websocket

from ..nuke_util.colors import set_tile_color_hsv
from ..nuke_util.graph import get_upstream_nodes
from ..nuke_util.pyside import QTimer
from .common import execute_in_main_thread, show_message
from .connection import GET, get_hostname_from_url
from .http_transfer import download_outputs
from .queue_manager import find_prompt_id, interrupt
from .generation_outputs import (
    create_read,
    inference_unregister,
    find_inference_file,
)


class ComfyJob:
    states = {}
    outputs = {}
    jobs = weakref.WeakSet()

    def __init__(
        self,
        run_node,
        settings,
        client_id="",
        prompt_id=None,
    ):
        self.run_node = run_node
        self.settings = settings
        self.client_id = client_id
        self.prompt_id = prompt_id
        self.data = None
        self.node_outputs = {}
        self.progress_title = "Inferencing - {}".format(
            self.progress_node_name(run_node)
        )
        self.progress_value = 0
        self.progress_message = ""
        self.progress_lock = threading.Lock()
        self.progress_closed = False
        self.progress_applied = None
        self.cancel_requested = threading.Event()
        self.progress = None
        self.progress_timer = None
        if nuke.GUI:
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("ComfyJob must be created on the main thread")
            self.progress = nuke.ProgressTask(self.progress_title)
            self.progress_timer = QTimer()
            self.progress_timer.setInterval(100)
            self.progress_timer.timeout.connect(self.refresh_progress)
            self.progress_timer.start()
        self.finished = threading.Event()
        self.cancelled = False
        self.execution_error = ""
        self.prompt_was_queued = bool(prompt_id)
        self.websocket = None
        self.websocket_thread = None
        self.monitor_thread = None
        self.run_name = run_node.fullName()
        self.jobs.add(self)

    @classmethod
    def cancel_run(cls, run_name):
        for job in list(cls.jobs):
            if job.run_name == run_name:
                job.cancel_requested.set()
                job.close_progress()

    @staticmethod
    def progress_node_name(run_node):
        gizmo = run_node.parent()
        if gizmo and gizmo.knob("comfyui_gizmo"):
            return gizmo.fullName()
        return run_node.fullName()

    @staticmethod
    def error_node_style(node_name, enable, message="", run_node=None):
        if run_node:
            node = run_node.parent().node(node_name)
        else:
            node = nuke.toNode(node_name)

        if not node:
            return

        if enable:
            set_tile_color_hsv(node, [0, 1, 1])
            message = " ".join(message.split()[:30])
            formatted_message = "\n".join(textwrap.wrap(message, width=30))
            node.knob("label").setValue("ERROR:\n" + formatted_message)
        else:
            node["tile_color"].setValue(0)
            node.knob("label").setValue("")

    @staticmethod
    def remove_all_error_style(root_node):
        for node in get_upstream_nodes(root_node):
            label_knob = node.knob("label")
            if "ERROR" in label_knob.value():
                ComfyJob.error_node_style(node.fullName(), False)

    @staticmethod
    def update_node(node_name, data, run_node, settings):
        with run_node.parent():
            if "ShowText" in node_name:
                ComfyJob.show_text_update(node_name, data)
            elif "PreviewImage" in node_name:
                ComfyJob.preview_image_update(node_name, data, settings)

    def collect_outputs(self, output):
        for item in output.get("nuke_data", []):
            self.node_outputs[item["key"]] = json.loads(item["value"])

    def collect_history_outputs(self):
        endpoint = "history/{}".format(self.prompt_id)
        history = GET(endpoint, self.settings, warning=False) or {}
        outputs = history.get(self.prompt_id, {}).get("outputs", {})
        for output in outputs.values():
            self.collect_outputs(output)
        return outputs

    @staticmethod
    def show_text_update(node_name, data):
        output = data.get("output", {})
        texts = output.get("text", [])
        text = texts[0] if texts else ""
        show_text_node = nuke.toNode(node_name)

        if not show_text_node or not text:
            return

        text_knob = show_text_node.knob("text")
        if text_knob:
            text_knob.setValue(text)

    @staticmethod
    def preview_image_update(node_name, data, settings):
        output = data.get("output", {})
        images = output.get("images", [])
        if not images:
            return

        filename = images[0].get("filename")
        if not filename:
            return

        preview_node = nuke.toNode(node_name)
        if not preview_node:
            return

        preview_node.begin()
        filename = "{}/temp/{}".format(settings["COMFYUI_DIR"], filename)
        read = nuke.toNode("read")
        if not read:
            read = nuke.createNode("Read", inpanel=False)
            read.setName("read")

        read.knob("file").setValue(filename)
        nuke.toNode("Output1").setInput(0, read)
        preview_node.knob("postage_stamp").setValue(True)
        preview_node.end()

    def set_progress(self, value, message="", include_ip=True):
        if message:
            hostname = ""
            url = self.settings["URL"][0]
            if include_ip and "127" not in url:
                hostname = get_hostname_from_url(url)
            if hostname:
                message = "{} ({}) ".format(message, hostname)

        with self.progress_lock:
            if self.progress_closed:
                return
            self.progress_value = value
            if message:
                self.progress_message = message
            current_message = self.progress_message

        if not nuke.GUI:
            print("{} : {}%".format(current_message, value))
        elif threading.current_thread() is threading.main_thread():
            self.refresh_progress()

    def close_progress(self):
        with self.progress_lock:
            self.progress_closed = True
        if threading.current_thread() is threading.main_thread():
            self.refresh_progress()

    def refresh_progress(self):
        with self.progress_lock:
            closed = self.progress_closed
            state = (self.progress_value, self.progress_message)

        if closed:
            if self.progress_timer:
                self.progress_timer.stop()
                self.progress_timer.timeout.disconnect(self.refresh_progress)
                self.progress_timer.deleteLater()
                self.progress_timer = None
            self.progress = None
            return

        progress = self.progress
        if not progress:
            return
        if state != self.progress_applied:
            progress.setProgress(state[0])
            if state[1]:
                progress.setMessage(state[1])
            self.progress_applied = state
        if not progress.isCancelled():
            return

        if self.progress_timer:
            self.progress_timer.stop()
        confirmed = nuke.ask("Are you sure? This will stop the ComfyUI inference")
        with self.progress_lock:
            closed = self.progress_closed
        if closed:
            self.refresh_progress()
            return
        if confirmed:
            self.cancel_requested.set()
            self.close_progress()
        else:
            self.restore_progress()
            if self.progress_timer:
                self.progress_timer.start()

    def restore_progress(self):
        with self.progress_lock:
            state = (self.progress_value, self.progress_message)
        self.progress = nuke.ProgressTask(self.progress_title)
        self.progress.setProgress(state[0])
        self.progress.setMessage(state[1])
        self.progress_applied = state

    def start_monitor(self):
        url = "{}/ws?clientId={}".format(
            self.settings["URL"][0].replace("http", "ws"),
            self.client_id,
        )
        self.websocket = websocket.WebSocketApp(
            url,
            on_message=self.handle_message,
            on_error=self.handle_websocket_error,
        )
        self.websocket_thread = threading.Thread(
            target=self.websocket.run_forever,
            daemon=True,
        )
        self.websocket_thread.start()
        self.monitor_thread = threading.Thread(
            target=self.monitor,
            daemon=True,
        )
        self.monitor_thread.start()

    def handle_message(self, websocket_client, message):
        try:
            if len(message) > 1024 * 200:
                self.set_progress(50, "Waiting to finish...")
                websocket_client.close()
                return
            message = json.loads(message)
        except Exception:
            return

        message_data = message.get("data") or {}
        if not message_data:
            return

        message_prompt_id = message_data.get("prompt_id")
        if self.prompt_id and message_prompt_id and message_prompt_id != self.prompt_id:
            return
        if message_prompt_id:
            self.prompt_id = message_prompt_id
            self.prompt_was_queued = True

        message_type = message.get("type")
        if message_type == "execution_start":
            self.settings["inference_time"] = time()
        elif message_type == "executed":
            node_name = message_data.get("node")
            self.collect_outputs(message_data.get("output") or {})
            execute_in_main_thread(
                self.update_node,
                args=(node_name, message_data, self.run_node, self.settings),
            )
        elif message_type == "progress":
            maximum = float(message_data.get("max") or 0.01)
            value = int(message_data.get("value", 0) * 100 / maximum)
            self.set_progress(value)
        elif message_type == "render_stage":
            self.set_progress(self.progress_value, message_data.get("message", ""))
        elif message_type == "executing":
            node_name = message_data.get("node")
            if node_name:
                self.set_progress(0, node_name)
            else:
                if not self.settings.get("HTTP_TRANSFER"):
                    self.close_progress()
                self.finished.set()
        elif message_type == "execution_error":
            self.execution_error = self.format_execution_error(message_data)
            self.report_error(self.execution_error, message_data)
            self.close_progress()
            self.finished.set()

    def handle_websocket_error(self, websocket_client, error):
        if "connected" in str(error):
            return

        websocket_client.close()
        self.execution_error = self.format_connection_error(error)
        self.report_error(self.execution_error)
        self.close_progress()
        self.finished.set()

    def format_execution_error(self, message_data):
        return message_data.get(
            "exception_message",
            "ComfyUI execution failed.",
        )

    def format_connection_error(self, error):
        return "Error: {}".format(error)

    def report_error(self, message, message_data=None):
        if not message_data:
            return

        execution_message = message_data.get("exception_message") or message
        execute_in_main_thread(
            self.error_node_style,
            args=(
                message_data.get("node_id"),
                True,
                execution_message,
                self.run_node,
            ),
        )

    def handle_cancellation(self):
        if not self.cancel_requested.is_set():
            return False

        self.cancelled = True
        interrupt(self.settings, self.client_id)
        execute_in_main_thread(inference_unregister, (self.run_node, self.settings))
        self.close_progress()
        self.finished.set()
        return True

    def update_queue_state(self):
        queue = GET("queue", self.settings, warning=False)
        if queue is None:
            return

        running = queue.get("queue_running", [])
        pending = queue.get("queue_pending", [])
        queue_items = running + pending

        if self.prompt_id:
            prompt_is_queued = any(
                len(item) > 1 and item[1] == self.prompt_id for item in queue_items
            )
        else:
            self.prompt_id = find_prompt_id(running, self.client_id)
            if not self.prompt_id:
                self.prompt_id = find_prompt_id(pending, self.client_id)
            prompt_is_queued = bool(self.prompt_id)

        if prompt_is_queued:
            self.prompt_was_queued = True
        elif self.prompt_was_queued:
            self.apply_history_outputs()
            self.finished.set()

    def apply_history_outputs(self):
        outputs = self.collect_history_outputs()
        for node_name, output in outputs.items():
            execute_in_main_thread(
                self.update_node,
                args=(node_name, {"output": output}, self.run_node, self.settings),
            )

    def monitor(self):
        check_count = 0
        while not self.finished.wait(0.1):
            if self.handle_cancellation():
                break

            check_count += 1
            if check_count < 10:
                continue

            check_count = 0
            self.update_queue_state()

        if self.websocket:
            self.websocket.close()

        self.cleanup()
        if self.cancelled:
            self.close_progress()
            return

        if self.settings.get("HTTP_TRANSFER") and not self.execution_error:
            error = download_outputs(
                self.prompt_id, self.settings, self.report_download
            )
            if self.cancel_requested.is_set():
                self.cancelled = True
                execute_in_main_thread(
                    inference_unregister, (self.run_node, self.settings)
                )
                return
            self.execution_error = error

        self.close_progress()
        execute_in_main_thread(self.finish_on_main_thread)

    def report_download(self, filename, progress):
        if self.cancel_requested.is_set():
            return False
        message = "Downloading from ComfyUI: " + filename
        self.set_progress(progress, message, include_ip=False)
        return True

    def finish_on_main_thread(self):
        self.close_progress()
        self.finish()

    def set_external_error(self, error):
        self.execution_error = error
        self.close_progress()
        self.finished.set()

    def wait(self):
        if self.monitor_thread:
            self.monitor_thread.join()

    def cleanup(self):
        return None

    def finish(self):
        error = self.execution_error
        read = None

        output_path = self.settings.get("output_filepath") or self.settings.get(
            "filename_prefix"
        )
        if not error and output_path:
            try:
                filename = find_inference_file(self.settings)
                if not filename:
                    error = "The ComfyUI job finished, but its output was not found."
                else:
                    read = create_read(
                        self.run_node,
                        self.data,
                        self.settings,
                        filename,
                    )
                    if not read:
                        error = (
                            "The ComfyUI job finished, but no Read node was created."
                        )
            except Exception:
                error = traceback.format_exc()
                print(error)

        if not error:
            self.remove_all_error_style(self.run_node)
            node_name = self.run_node.fullName()
            self.states[node_name] = copy.deepcopy(self.data)
            ComfyJob.outputs[node_name] = self.node_outputs

        if error:
            self.finish_with_error(error)
            return

        try:
            self.finish_succeeded(read)
        except Exception:
            error = traceback.format_exc()
            print(error)
            show_message(error)

    def finish_with_error(self, error):
        self.execution_error = error
        self.finish_failed(error)

    def finish_succeeded(self, read):
        raise NotImplementedError(
            "ComfyJob subclasses must implement finish_succeeded()."
        )

    def finish_failed(self, error):
        show_message(error)
