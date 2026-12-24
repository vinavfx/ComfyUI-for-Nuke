# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import os
import threading
import nuke  # type: ignore
from .src import (
    common,
    console,
    batch_execution,
    queue_manager,
    queue_recovery,
    generation_outputs,
    media_import as media_import_module,
    update_menu,
    scripts,
    workflow_importer,
    workflow_input,
    workflow_submission,
)
from functools import partial
from .settings import UPDATE_MENU_AT_START, COMFYUI2NUKE

media_import = media_import_module
add_inference_start = workflow_submission.add_inference_start
remove_inference_start = workflow_submission.remove_inference_start
add_run_handler = batch_execution.add_run_handler
nuke.addOnCreate(generation_outputs.reset_copied_register)


def setup():
    workflow_input.install()
    threading.Thread(target=common.init_startup_scan, daemon=True).start()
    nuke.addOnScriptLoad(queue_recovery.start_queue_recovery)

    icon = "{}/icons/comfyui_icon.png".format(COMFYUI2NUKE)
    comfyui_menu = nuke.menu("Nodes").addMenu("ComfyUI", icon=icon)

    icon_gray = "{}/icons/comfyui_icon_gray.png".format(COMFYUI2NUKE)
    nodes_dir = os.path.join(COMFYUI2NUKE, "nodes")

    refresh_icon = "{}/icons/refresh.png".format(COMFYUI2NUKE)
    basic_icon = "{}/icons/basic.png".format(COMFYUI2NUKE)
    workflow_icon = "{}/icons/workflow.png".format(COMFYUI2NUKE)
    gizmos_icon = "{}/icons/gizmos.png".format(COMFYUI2NUKE)
    scripts_icon = "{}/icons/scripts.png".format(COMFYUI2NUKE)
    console_icon = "{}/icons/console.png".format(COMFYUI2NUKE)

    comfyui_menu.addCommand("Update all ComfyUI", update_menu.update, "", refresh_icon)

    comfyui_menu.addCommand(
        "Import Workflow", workflow_importer.import_workflow, "", workflow_icon
    )

    comfyui_menu.addMenu("Basic Nodes", basic_icon)
    comfyui_menu.addMenu("Scripts", scripts_icon)
    comfyui_menu.addMenu("Gizmos", gizmos_icon)

    def create_node(nk):
        node = nuke.nodePaste(os.path.join(nodes_dir, nk))
        node.showControlPanel()

    for dirname in os.listdir(nodes_dir):
        folder = os.path.join(nodes_dir, dirname)

        if not os.path.isdir(folder):
            continue

        for nk in os.listdir(folder):
            if not nk.split(".")[-1] == "nk":
                continue

            name = "{}/{}".format(
                "Basic Nodes" if dirname == "ComfyUI" else dirname, nk.split(".")[0]
            )

            path_nk = os.path.join(folder, nk)
            comfyui_menu.addCommand(name, partial(create_node, path_nk), "", icon_gray)

    comfyui_menu.addCommand(
        "Scripts/Knob to Input", scripts.knob2input.knob_to_input, icon=icon_gray
    )

    comfyui_menu.addCommand(
        "Scripts/Force Output",
        scripts.force_output_connection.force_output,
        icon=icon_gray,
    )

    comfyui_menu.addCommand(
        "Scripts/Unlink Dependencies",
        scripts.unlink_dependencies.unlink_dependencies,
        icon=icon_gray,
    )

    comfyui_menu.addCommand(
        "Scripts/Force ComfyUI Scan",
        common.force_comfyui_scan,
        icon=icon_gray,
    )

    comfyui_menu.addCommand(
        "Scripts/Export Workflow",
        scripts.export_workflow.export_workflow,
        icon=icon_gray,
    )

    comfyui_menu.addCommand(
        "Scripts/Copy Workflow", scripts.export_workflow.copy_workflow, icon=icon_gray
    )

    comfyui_menu.addCommand(
        "Scripts/Execute Runs", batch_execution.execute_runs, "Ctrl+R", icon=icon_gray
    )

    comfyui_menu.addCommand(
        "Scripts/Execute Runs +",
        batch_execution.execute_runs_plus,
        "Ctrl+Shift+R",
        icon=icon_gray,
    )

    comfyui_menu.addCommand(
        "Scripts/Show Queue", queue_manager.show_queue, icon=icon_gray
    )

    comfyui_menu.addCommand(
        "Scripts/Restore Queue Progress",
        queue_recovery.restore_queue_progress,
        icon=icon_gray,
    )

    comfyui_menu.addCommand("Scripts/Show Data", scripts.show_data, icon=icon_gray)

    comfyui_menu.addCommand(
        "Scripts/Reload Node", scripts.reload_node.reload_node, icon=icon_gray
    )

    comfyui_menu.addCommand(
        "Scripts/Restore RunNode Generations",
        generation_outputs.restore_run_generations,
        icon=icon_gray,
    )

    comfyui_menu.addCommand("Console", console.show_console, icon=console_icon)

    if UPDATE_MENU_AT_START:
        update_menu.update()
