# SPDX-License-Identifier: Apache-2.0
"""Scene export cooks multithreaded VEX that reads Python-expression parameters, without a deadlock.

A Wrangle over 262,144 points reads chf("lift"); "lift" is an HScript expression ch("pylift"), "pylift" a Python
expression that evaluates "pybase", itself a Python expression. VEX runs on TBB worker threads and each needs the
Python GIL for these expressions while the calling thread waits for them. Each case builds such a network in a
fresh hython process and exports the scene through the render view's own call (registry Entry.apply, then
Session.wait for the first image), so that the native export itself cooks the network:

  roots   the network is the rendered geometry (the cook in scene root acquisition);
  motion  deformation blur; the network is cooked at the nominal time first, so the shutter samples cook it
          during scene preparation;
  camera  the camera's position is an expression centroid() of the network (camera capture cooks it); this
          case enters at Session.apply, the call Entry.apply makes, because Entry.apply first reads the
          camera through hou, which would cook the network itself.

A deadlock never returns: each case runs in a child process with a hard time limit, and a child still running
then is killed with its whole process tree and reported as hung. The case also checks that the expressions
really ran on several threads (otherwise it would prove nothing). Scene in memory, never saved.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support.paths import artifacts_root

CASES = ("roots", "motion", "camera")
TIME_LIMIT = 120.0

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("out", nargs="?", type=Path, help="Report folder (default: the test artifacts folder)")
parser.add_argument("--case", choices=CASES, help="Run one case in this process (the child)")
parser.add_argument("--time-limit", type=float, default=TIME_LIMIT)
args = parser.parse_args()
out = (args.out or artifacts_root() / "stage3/native-scene/gil-cooks").resolve()
out.mkdir(parents=True, exist_ok=True)


def kill_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        process.kill()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()


def parent():
    report = dict(result="running", scope=__doc__, time_limit_seconds=args.time_limit, cases=[])
    for case in CASES:
        result_file = out / (case + ".json")
        result_file.unlink(missing_ok=True)
        started = time.monotonic()
        with (out / (case + ".log")).open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), str(out), "--case", case],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                code = process.wait(timeout=args.time_limit)
                outcome = None
            except subprocess.TimeoutExpired:
                kill_tree(process)
                code, outcome = None, "hung"
        row = dict(case=case, seconds=round(time.monotonic() - started, 2), exit_code=code)
        child = json.loads(result_file.read_text(encoding="utf-8")) if result_file.exists() else {}
        if child.get("result") == "passed" and outcome == "hung":
            outcome = "hung at exit"
        elif outcome is None:
            outcome = "passed" if code == 0 and child.get("result") == "passed" else "failed"
        row.update(outcome=outcome, child=child)
        report["cases"].append(row)
        print(json.dumps(dict(case=case, outcome=outcome, seconds=row["seconds"])), flush=True)
    failed = [row["case"] for row in report["cases"] if row["outcome"] != "passed"]
    report["result"] = "failed" if failed else "passed"
    if failed:
        report["failed_cases"] = failed
    report["untested"] = (
        "The interactive viewer's own timer and other entry points that use the same scope (COP images, object"
        " stylesheets, pose previews, VOP queries) are not driven by this test"
    )
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(dict(result=report["result"], failed=failed)))
    return 1 if failed else 0


def python_channels(parent_node, name, points_per_side=512):
    """Grid -> Wrangle whose chf() reaches two chained Python expressions; returns the Wrangle."""
    import hou

    grid = parent_node.createNode("grid", name + "_grid")
    grid.setParms(dict(rows=points_per_side, cols=points_per_side, sizex=2, sizey=2))
    wrangle = parent_node.createNode("attribwrangle", name)
    wrangle.setInput(0, grid)
    wrangle.parm("class").set(wrangle.parm("class").menuItems().index("point"))
    for parm in ("lift", "pylift", "pybase", "serial"):
        wrangle.addSpareParmTuple(hou.FloatParmTemplate(parm, parm, 1))
    wrangle.parm("lift").setExpression('ch("pylift")', hou.exprLanguage.Hscript)
    wrangle.parm("pylift").setExpression('hou.pwd().parm("pybase").eval() * 0.5', hou.exprLanguage.Python)
    # Records each evaluating thread. Reads "serial" (an edit of it makes Houdini evaluate the chain again
    # instead of reusing cached values) and the frame (shutter samples evaluate it again).
    wrangle.parm("pybase").setExpression(
        "__import__('hou').session.__dict__.setdefault('gil_threads', set()).add("
        "__import__('threading').get_ident()) or 0.25 + 0.0 * (hou.pwd().parm('serial').eval() + hou.frame())",
        hou.exprLanguage.Python,
    )
    wrangle.parm("snippet").set('@P.y += chf("lift") * (1.0 + 0.1 * sin(@ptnum));')
    return wrangle


def child(case):
    import hou

    result_file = out / (case + ".json")
    row = dict(result="running", case=case, stages=[])

    def stage(name):
        row["stages"].append(dict(stage=name, at=round(time.monotonic() - started, 3)))
        result_file.write_text(json.dumps(row, indent=2), encoding="utf-8")

    started = time.monotonic()
    try:
        from cycles_houdini import device_selection, native_scene, object_properties, registry

        obj = hou.node("/obj")
        camera = obj.createNode("cam", "gil_camera")
        camera.setParms(dict(tz=6, resx=64, resy=36))
        rendered = obj.createNode("geo", "gil_source", run_init_scripts=False)
        object_properties.install(rendered)
        if case == "camera":
            # A plain box renders; the network is only read by the camera's centroid() expression.
            rendered.createNode("box").setRenderFlag(True)
            network = python_channels(rendered, "python_channels")
            camera.parm("tx").setExpression(f'centroid("{network.path()}", D_X) * 0', hou.exprLanguage.Hscript)
        else:
            network = python_channels(rendered, "python_channels")
            network.setRenderFlag(True)
            network.setDisplayFlag(True)
        rop = hou.node("/out").createNode("cycles_ipr", "gil_rop")
        rop.setParms(
            dict(
                camera=camera.path(),
                resx=64,
                resy=36,
                ipr_samples=1,
                samples=1,
                ipr_adaptive_sampling=0,
                adaptive_sampling=0,
                ipr_use_denoise=0,
                use_denoise=0,
                allowmotionblur=int(case == "motion"),
                world_source="color",
            )
        )
        if case == "motion":
            menu = rop.parm("geometry_motion").parmTemplate().menuItems()
            rop.parm("geometry_motion").set(next(item for item in menu if "deform" in item.lower()))
        device_selection.set_devices(rop, "CPU")
        # A cook through hou (which releases the GIL itself) proves the expressions run on several threads.
        hou.session.__dict__["gil_threads"] = set()
        network.geometry()
        threads = len(hou.session.__dict__["gil_threads"])
        row["expression_threads"] = threads
        assert threads > 1, "The Python expressions ran on one thread only; the case cannot show a deadlock"
        lift = network.geometry().point(0).position()[1]
        assert abs(lift - 0.125) < 1e-6, lift
        stage("scene built")
        update = native_scene.capture(rop)
        entry = registry.for_rop(rop, native_scene.configuration(rop))
        # Edit the network after the export read the scene: the native export cooks it and evaluates the
        # expressions again.
        network.parm("serial").set(1.0)
        if case == "motion":
            network.geometry()  # nominal time cooked here; the shutter samples are left to the export
        hou.session.__dict__["gil_threads"] = set()
        stage("export")
        applied = time.monotonic()
        # The render view's Entry.apply reads the camera through hou first (camera_signature), which would cook
        # the camera case's network itself; that case enters at the session call Entry.apply makes next.
        if case == "camera":
            submission = entry.session.apply(update, at_time=hou.time())
        else:
            submission = entry.apply(update, hou.time())
        row["export_seconds"] = round(time.monotonic() - applied, 3)
        stage("exported")
        frame = entry.session.wait(submission, timeout=60)
        status = entry.session.status()
        assert frame and not status.get("error"), status
        row["frame"] = {key: frame.get(key) for key in ("width", "height", "samples", "complete")}
        row["export_cook_threads"] = len(hou.session.__dict__["gil_threads"])
        assert row["export_cook_threads"] >= 1, "The export did not cook the network"
        stage("rendered")
        row["result"] = "passed"
    except Exception:
        row.update(result="failed", error=traceback.format_exc())
    try:
        from cycles_houdini import registry

        registry.close_all()
    except Exception:
        row.setdefault("close_error", traceback.format_exc())
    row["seconds"] = round(time.monotonic() - started, 3)
    result_file.write_text(json.dumps(row, indent=2), encoding="utf-8")
    print(json.dumps(dict(case=case, result=row["result"])), flush=True)
    return 0 if row["result"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(child(args.case) if args.case else parent())
