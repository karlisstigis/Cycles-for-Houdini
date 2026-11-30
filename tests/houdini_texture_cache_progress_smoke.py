# SPDX-License-Identifier: Apache-2.0
"""Texture cache Generate and Clear buttons as the Houdini interface runs them.

hou.isUIAvailable() is patched to True, so the buttons open an interruptable
operation and a message. A stand-in with exactly the signatures of
hou.InterruptableOperation in Houdini 22.0 rejects a wrong argument count as
Houdini does, and the message window is replaced. No window opens.
"""

from support.paths import artifacts_root

import argparse
import json
import math
from pathlib import Path
import time
from unittest.mock import patch

import hou
import numpy as np
import OpenImageIO as OIIO
import cycles_houdini as ch
from cycles_houdini import texture_cache as cache
from cycles_houdini.device_selection import set_devices

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--report", type=Path, default=artifacts_root() / "stage3/textures/cache-progress/report.json")
args = parser.parse_args()
folder = args.report.parent / str(time.time_ns())
folder.mkdir(parents=True)
report = dict(result="running", checks=[])


class StrictOperation:
    """hou.InterruptableOperation with the Houdini 22.0 signatures; records every update."""

    instances = []
    interrupt_at = None  # Raise hou.OperationInterrupted on this update (counted from 1).
    failure = None  # Raise this exception from every update.

    def __init__(self, operation_name, long_operation_name=None, open_interrupt_dialog=False, timeout_ms=0):
        assert isinstance(operation_name, str), operation_name
        assert long_operation_name is None or isinstance(long_operation_name, str), long_operation_name
        self.names = (operation_name, long_operation_name, bool(open_interrupt_dialog))
        self.updates = []
        self.open = False
        StrictOperation.instances.append(self)

    def __enter__(self):
        self.open = True
        return self

    def __exit__(self, *_):
        self.open = False
        return False

    def _update(self, kind, percentage, status=None):
        assert self.open, "Progress outside the operation"
        percentage = float(percentage)  # Houdini converts to double and rejects other types.
        if status is not None and not isinstance(status, str):
            raise TypeError("long_op_status must be a string")
        assert percentage < 0 or 0 <= percentage <= 1, percentage
        self.updates.append((kind, percentage, status))
        if StrictOperation.failure is not None:
            raise StrictOperation.failure
        if StrictOperation.interrupt_at == len(self.updates):
            raise hou.OperationInterrupted("Interrupted by the test")

    def updateProgress(self, percentage=-1.0):
        self._update("short", percentage)

    def updateLongProgress(self, percentage=-1.0, long_op_status=None):
        self._update("long", percentage, long_op_status)


class Ui:
    def __init__(self):
        self.messages = []

    def displayMessage(self, text, *_, **options):
        self.messages.append(dict(text=text, details=options.get("details", "")))
        return 0


def check(name, condition, detail=None):
    report["checks"].append(dict(name=name, passed=bool(condition), detail=detail))
    assert condition, (name, detail)


# The stand-in fails exactly where Houdini does.
try:
    StrictOperation("signature").__enter__().updateProgress(0.5, "text")
    rejected = False
except TypeError:
    rejected = True
check("stand-in rejects a status text in updateProgress, as Houdini does", rejected)
StrictOperation.instances.clear()

source = folder / "progress-image.exr"
spec = OIIO.ImageSpec(16, 16, 4, OIIO.FLOAT)
output = OIIO.ImageOutput.create(str(source))
assert output.open(str(source), spec) and output.write_image(np.full((16, 16, 4), 0.5, np.float32)) and output.close()
builder = ch.create_material(hou.node("/mat"), "cache_progress_surface", shader="emission")
texture = builder.createNode("cycles::image_texture::1", "file_image")
texture.parm("filename").set(str(source))
texture.parm("colorspace").set("data")
emission = next(node for node in builder.children() if node.type().name() == "cycles::emission::1")
emission.setNamedInput("color", texture, "color")
geo = hou.node("/obj").createNode("geo", "cache_progress_receiver", run_init_scripts=False)
grid = geo.createNode("grid")
grid.setDisplayFlag(True)
grid.setRenderFlag(True)
geo.parm("shop_materialpath").set(builder.path())
camera = hou.node("/obj").createNode("cam", "cache_progress_camera")
camera.parm("tz").set(5)
rop = hou.node("/out").createNode("cycles_ipr", "cache_progress_buttons")
set_devices(rop, "CPU")
rop.setParms(
    dict(
        source_mode="objects",
        objectroot="/obj",
        vobject=geo.name(),
        lights="",
        use_material_assignments=1,
        camera=camera.path(),
        resx=8,
        resy=8,
        use_denoise=0,
        world_source="color",
    )
)
# Keep the generated copy in this test's folder rather than beside the unsaved scene ($HIP).
rop.parm("texture_cache_folder").set((folder / "cycles_tx").as_posix())


def press(action):
    """The button's callback with the interface code path; returns (report, operation, messages)."""
    ui = Ui()
    StrictOperation.instances.clear()
    with (
        patch.object(hou, "isUIAvailable", return_value=True),
        patch.object(hou, "InterruptableOperation", StrictOperation),
        patch.object(hou, "ui", ui, create=True),
    ):
        rop.parm("texture_cache_" + action).pressButton()
    assert len(StrictOperation.instances) == 1, StrictOperation.instances
    return rop.cachedUserData("cycles_houdini.texture_cache"), StrictOperation.instances[0], ui.messages


try:
    generated, operation, messages = press("generate")
    check("generate reports no errors", generated and not generated["errors"], generated)
    check("generate creates the cache image", len(generated["generated"]) == 1, generated)
    check("generate opens an interrupt dialog", operation.names[2], operation.names)
    long = [update for update in operation.updates if update[0] == "long"]
    check("generate reports progress with status text", len(long) >= 3 and all(text for _, _, text in long), long)
    check("generate progress ends complete", long[-1][1:] == (1.0, "Complete"), long[-1])
    check("generate shows one message", len(messages) == 1 and "0 errors" in messages[0]["text"], messages)
    check(
        "generate message is the plain summary",
        messages[0]["text"].startswith("Texture cache: 1 generated; 0 already there") and not messages[0]["details"],
        messages,
    )
    report["generate"] = dict(report=generated, updates=operation.updates, messages=messages)

    cleared, operation, messages = press("clear")
    check("clear reports no errors", cleared and not cleared["errors"], cleared)
    check("clear removes what generate made", set(cleared["cleared"]) == set(generated["generated"]), cleared)
    check("clear reports progress", any(kind == "long" for kind, _, _ in operation.updates), operation.updates)
    check("clear shows one message", len(messages) == 1 and "0 errors" in messages[0]["text"], messages)
    check(
        "clear message is the plain summary",
        messages[0]["text"] == "Texture cache: 1 cleared; 0 unowned or ineligible; 0 errors."
        and not messages[0]["details"],
        messages,
    )
    report["clear"] = dict(report=cleared, updates=operation.updates, messages=messages)

    # An interrupt from the dialog propagates; nothing is reported or shown.
    rop.setCachedUserData("cycles_houdini.texture_cache", "before interrupt")
    ui = Ui()
    for interrupt_at in (1, 2):
        StrictOperation.interrupt_at = interrupt_at
        try:
            with (
                patch.object(hou, "isUIAvailable", return_value=True),
                patch.object(hou, "InterruptableOperation", StrictOperation),
                patch.object(hou, "ui", ui, create=True),
            ):
                cache.generate_from_rop(dict(node=rop))
            interrupted = False
        except hou.OperationInterrupted:
            interrupted = True
        finally:
            StrictOperation.interrupt_at = None
        check(f"interrupt at update {interrupt_at} propagates", interrupted)
    check(
        "an interrupt leaves no report and no message",
        rop.cachedUserData("cycles_houdini.texture_cache") == "before interrupt" and not ui.messages,
        ui.messages,
    )

    # A fault in the progress call itself is not a texture problem of the scene:
    # it must not be turned into a report entry and swallowed.
    StrictOperation.failure = TypeError("progress call rejected")
    try:
        with (
            patch.object(hou, "isUIAvailable", return_value=True),
            patch.object(hou, "InterruptableOperation", StrictOperation),
            patch.object(hou, "ui", ui, create=True),
        ):
            cache.generate_from_rop(dict(node=rop))
        raised = None
    except Exception as error:
        raised = error
    finally:
        StrictOperation.failure = None
    check(
        "a failing progress call raises instead of becoming a scene error",
        raised is not None and isinstance(raised.__cause__, TypeError),
        repr(raised),
    )
    check(
        "a failing progress call leaves no report and no message",
        rop.cachedUserData("cycles_houdini.texture_cache") == "before interrupt" and not ui.messages,
        ui.messages,
    )
    check("the source image is unchanged", math.isclose(float(OIIO.ImageBuf(str(source)).getpixel(0, 0)[0]), 0.5))
    report["result"] = "passed"
except BaseException as error:
    report.update(result="failed", error=repr(error))
    raise
finally:
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
print(json.dumps(dict(result=report["result"], report=str(args.report), checks=len(report["checks"]))))
