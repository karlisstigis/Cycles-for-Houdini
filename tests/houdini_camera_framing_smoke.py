# SPDX-License-Identifier: Apache-2.0
"""A sphere stays round and correctly sized in wide, square and tall images.

Perspective and orthographic cameras, with square and non-square pixels, in the
interactive renderer and one final render. Picking at known pixels, through the
renderer's position plane and through a host camera ray, finds the sphere inside
its rendered outline and nothing outside it.
"""

from support.paths import artifacts_root
import pass_fixtures as pass_fixture

import argparse
import json
import math
from pathlib import Path
import traceback

import hou
import numpy as np
import OpenImageIO as oiio
from cycles_houdini import native_scene, registry
from cycles_houdini.device_selection import set_devices
from cycles_houdini.viewer import viewer_pick

parser = argparse.ArgumentParser()
parser.add_argument("--device", default="CPU")
parser.add_argument("--report", type=Path, default=artifacts_root() / "stage2/cameras/framing/report.json")
args = parser.parse_args()
args.report.parent.mkdir(parents=True, exist_ok=True)
report = dict(result="running", device=args.device, cases=[])

DISTANCE, FOCAL, ORTHOWIDTH = 10.0, 80.0, 6.0
# (name, projection, width, height, pixel aspect). Non-square pixels make a tall
# raster a wide image (90x160 at 2) and a wide raster a tall image (160x90 at 0.5).
CASES = (
    ("perspective_landscape", "perspective", 160, 90, 1.0),
    ("perspective_square", "perspective", 120, 120, 1.0),
    ("perspective_portrait", "perspective", 90, 160, 1.0),
    ("perspective_portrait_wide_pixels", "perspective", 90, 160, 2.0),
    ("perspective_landscape_narrow_pixels", "perspective", 160, 90, 0.5),
    ("orthographic_landscape", "orthographic", 160, 90, 1.0),
    ("orthographic_portrait", "orthographic", 90, 160, 1.0),
    ("orthographic_portrait_wide_pixels", "orthographic", 90, 160, 2.0),
)

root = hou.node("/obj").createNode("subnet", "camera_framing")
ball = root.createNode("geo", "ball", run_init_scripts=False)
sphere = ball.createNode("sphere")
sphere.parm("type").set(2)  # Polygon mesh: Houdini intersects the same surface.
sphere.parmTuple("rad").set((1, 1, 1))
sphere.parm("rows").set(48)
sphere.parm("cols").set(96)
sphere.setDisplayFlag(True)
sphere.setRenderFlag(True)
camera = root.createNode("cam", "camera")
camera.parmTuple("t").set((0, 0, DISTANCE))
camera.parm("focal").set(FOCAL)
camera.parm("orthowidth").set(ORTHOWIDTH)
rop = hou.node("/out").createNode("cycles_ipr", "camera_framing")
set_devices(rop, args.device)
pass_fixture.set_parameters(
    rop,
    dict(
        source_mode="objects",
        objectroot=root.path(),
        vobject="*",
        lights="",
        camera=camera.path(),
        samples=4,
        ipr_samples=4,
        use_denoise=0,
        ipr_use_denoise=0,
        adaptive_sampling=0,
        ipr_adaptive_sampling=0,
        allowmotionblur=0,
        render_threads=4,
        material_kind="emission",
        pass_position=1,
    ),
)
rop.parmTuple("basecolor").set((1, 1, 1))
rop.parmTuple("background").set((0, 0, 0))


def expected_diameters(projection, width, pixel_aspect):
    """Sphere diameter in pixels across and up. Houdini: aperture and Ortho Width span the image width."""
    if projection == "perspective":
        half_tangent = camera.evalParm("aperture") / (2 * FOCAL)
        across = width / (half_tangent * math.sqrt(DISTANCE**2 - 1))
    else:
        across = 2 * width / ORTHOWIDTH
    # A pixel covers pixel_aspect times more width than height.
    return across, across * pixel_aspect


def within(measured, expected):
    return abs(measured - expected) <= 1.5 + 0.03 * expected


def outline(mask):
    ys, xs = np.where(mask)
    assert len(xs), "No sphere in the image"
    return dict(
        width=int(xs.max() - xs.min() + 1),
        height=int(ys.max() - ys.min() + 1),
        centre=(float(xs.mean()), float(ys.mean())),
    )


def check_outline(name, measured, width, height, across, up):
    assert within(measured["width"], across), (name, "sphere width", measured, across)
    assert within(measured["height"], up), (name, "sphere height", measured, up, "stretched vertically")
    cx, cy = measured["centre"]
    assert abs(cx - (width - 1) / 2) <= 1 and abs(cy - (height - 1) / 2) <= 1, (name, "off centre", measured)


def picks(name, frame, mask, width, height, pixel_aspect, across, up):
    """mask rows are bottom-up, as the viewer's full-raster pixel coordinates."""
    cx, cy = width // 2, height // 2
    inside = [(cx, cy), (cx, cy + round(0.35 * up)), (cx + round(0.35 * across), cy)]
    outside = [(cx, cy + round(0.7 * up)), (cx + round(0.7 * across), cy)]
    outside = [(x, y) for x, y in outside if x < width and y < height]
    assert outside, (name, "no pixel outside the sphere to pick")
    footprint = 2 * DISTANCE * camera.evalParm("aperture") / (2 * FOCAL) / width
    if camera.evalParm("projection") == 1:
        footprint = ORTHOWIDTH / width
    results = []
    for x, y in inside + outside:
        expected = (x, y) in inside
        assert bool(mask[y, x]) == expected, (name, "rendered outline at pixel", (x, y), expected)
        ray = viewer_pick.camera_ray(camera, x, y, width, height, pixel_aspect)
        hit = viewer_pick.identify(rop, camera, ray=ray)
        assert (hit is not None and hit.owner == ball) == expected, (name, "host ray pick", (x, y), expected)
        record = dict(pixel=[x, y], inside=expected, host_ray_hit=hit is not None)
        if expected:
            position = viewer_pick.plane_value(frame, "position", x, y)
            assert position is not None and abs(math.dist(position, (0, 0, 0)) - 1) < 0.05, (name, position)
            hit = viewer_pick.identify(rop, camera, position=position)
            assert hit is not None and hit.owner == ball, (name, "renderer position pick", (x, y))
            # The host ray through this pixel passes the renderer's own hit.
            origin, direction = ray
            offset = hou.Vector3(position) - origin
            miss = (offset - direction * offset.dot(direction)).length()
            assert miss < 1.5 * footprint, (name, "host ray and rendered position disagree", (x, y), miss)
            record.update(position=list(position), host_ray_distance=miss)
        results.append(record)
    return results


try:
    for name, projection, width, height, pixel_aspect in CASES:
        camera.parm("projection").set(1 if projection == "orthographic" else 0)
        camera.parm("resx").set(width)
        camera.parm("resy").set(height)
        pass_fixture.set_parameters(rop, dict(resx=width, resy=height, pixel_aspect=pixel_aspect))
        across, up = expected_diameters(projection, width, pixel_aspect)
        with registry.session_from_configuration(native_scene.configuration(rop)) as session:
            frame = session.wait(session.apply(native_scene.capture(rop)), timeout=120)
        assert (frame["full_width"], frame["full_height"]) == (width, height), (name, frame["full_width"])
        combined = frame["planes"]["combined"]
        pixels = np.frombuffer(combined["pixels"], np.float32).reshape(height, width, combined["channels"])
        mask = pixels[:, :, :3].max(axis=2) > 0.5
        measured = outline(mask)
        check_outline(name, measured, width, height, across, up)
        record = dict(
            name=name,
            route="interactive",
            width=width,
            height=height,
            pixel_aspect=pixel_aspect,
            expected=[round(across, 2), round(up, 2)],
            measured=measured,
            picks=picks(name, frame, mask, width, height, pixel_aspect, across, up),
        )
        report["cases"].append(record)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Final renders share the camera conversion; check one tall image on disk.
    name, width, height = "final_perspective_portrait", 90, 160
    camera.parm("projection").set(0)
    image = args.report.parent / (name + ".exr")
    pass_fixture.set_parameters(rop, dict(resx=width, resy=height, pixel_aspect=1, pass_position=0, picture=str(image)))
    rop.render(frame_range=(hou.frame(), hou.frame()))
    source = oiio.ImageInput.open(str(image))
    assert source is not None, oiio.geterror()
    try:
        pixels = np.asarray(source.read_image(format=oiio.FLOAT))
    finally:
        source.close()
    assert pixels.shape[:2] == (height, width), pixels.shape
    measured = outline(pixels[:, :, :3].max(axis=2) > 0.5)
    across, up = expected_diameters("perspective", width, 1)
    check_outline(name, measured, width, height, across, up)
    report["cases"].append(dict(name=name, route="final", width=width, height=height, measured=measured))
    report["result"] = "passed"
except BaseException as error:
    report.update(result="failed", error=repr(error), traceback=traceback.format_exc())
    raise
finally:
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(dict(result=report["result"], report=str(args.report), cases=len(report["cases"]))))
