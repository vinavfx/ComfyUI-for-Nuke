# -----------------------------------------------------------
# AUTHOR --------> Francisco Contreras
# OFFICE --------> Senior VFX Compositor, Software Developer
# WEBSITE -------> https://vinavfx.com
# -----------------------------------------------------------
import os
import nuke  # type: ignore
import shutil

from .common import apply_transfer_mode, get_settings
from .http_transfer import upload_file


def import_media():
    settings = get_settings()
    input_dir = settings["INPUT_DIRECTORY"]
    filepath = nuke.getFilename("Upload Media", "*.jpg *.exr *.png *.mp3 *.wav")

    if not filepath:
        return

    this = nuke.thisNode()

    list_knob = this.knob("audio_")
    if not list_knob:
        list_knob = this.knob("image_")

    if not list_knob:
        return

    copied = False
    for url in settings["URL"]:
        server_settings = {"URL": [url]}
        apply_transfer_mode(server_settings)
        if not server_settings["HTTP_TRANSFER"]:
            if input_dir and not copied:
                shutil.copy(filepath, input_dir)
                copied = True
            continue
        try:
            upload_file("", filepath, server_settings)
        except Exception as error:
            nuke.message("Error uploading to {}: {}".format(url, error))

    filename = os.path.basename(filepath)
    updated_options = list_knob.values()

    if filename not in updated_options:
        updated_options.append(filename)

    list_knob.setValues(updated_options)
    list_knob.setValue(filename)
