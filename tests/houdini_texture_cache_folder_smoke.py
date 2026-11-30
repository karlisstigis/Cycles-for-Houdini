# SPDX-License-Identifier: Apache-2.0
"""Texture Cache Folder: one evaluated folder for the buttons, live, final and SOHO renders; flat names that
follow the engine; in-place replacement of changed images; safe Clear, including the earlier layout."""

from array import array
import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
import time

import hou
import numpy as np
import OpenImageIO as OIIO
import PyOpenColorIO as OCIO
import cycles_houdini as ch
from cycles_houdini import native_scene
from cycles_houdini import texture_cache as cache
from cycles_houdini.device_selection import set_devices
from cycles_houdini.ipr import registry
from support.paths import artifacts_root

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--device", default="CPU")
parser.add_argument("--report", type=Path)
args = parser.parse_args()
root = artifacts_root() / "texture-cache-folder" / str(time.time_ns())
scene, library, shared = root / "scene", root / "library", root / "shared"
scene.mkdir(parents=True)
hou.hipFile.setName(str(scene / "shot.hip"))
native = ch.load()
checks = []


def same(a, b):
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def write(path, color, size=64):
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = OIIO.ImageSpec(size, size, 4, OIIO.FLOAT)
    # Uncompressed: equal dimensions give equal file sizes, whatever the colour.
    spec.attribute("compression", "none")
    output = OIIO.ImageOutput.create(str(path))
    pixels = np.ones((size, size, 4), dtype=np.float32) * np.asarray((*color, 1), dtype=np.float32)
    assert output.open(str(path), spec) and output.write_image(pixels) and output.close(), path


def tree(folder):
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*")) if folder.exists() else []


def copies(folder, name):
    return sorted(path.name for path in Path(folder).glob(name + ".*.tx")) if Path(folder).is_dir() else []


def tx_color(path):
    reader = OIIO.ImageInput.open(str(path))
    assert reader, path
    pixels = reader.read_image(format=OIIO.FLOAT)
    reader.close()
    return np.asarray(pixels[0, 0, :3])


def material(path, colorspace="data", alpha="channel_packed"):
    return dict(
        key="surface",
        kind="graph",
        graph=dict(
            schema_version=1,
            nodes=[
                dict(
                    id="file",
                    definition="cycles/image_texture/1",
                    parameters=dict(filename=str(path), colorspace=colorspace, alpha_type=alpha),
                ),
                dict(id="light", definition="cycles/emission/1", parameters=dict(strength=1.0)),
            ],
            links=[dict(**{"from": dict(node="file", socket="color"), "to": dict(node="light", socket="color")})],
            surface=dict(node="light", socket="emission"),
        ),
    )


def plan(path, folder, colorspace="data", alpha="channel_packed"):
    handle = native.create("CPU", 8, 8, 1, False, False, False, False, None, True, 1)
    try:
        owned = native.apply(handle, dict(materials=[material(path, colorspace, alpha)]), hou.time(), False)
        return native.texture_cache_plan(owned, str(folder))
    finally:
        native.close(handle)


def center(frame):
    pixels = array("f")
    pixels.frombytes(frame["planes"]["combined"]["pixels"])
    return np.asarray(pixels).reshape((8, 8, 4))[4, 4, :3]


# Scene: an emissive grid showing one image texture through an orthographic camera.
geo = hou.node("/obj").createNode("geo", "cache_folder_receiver", run_init_scripts=False)
grid = geo.createNode("grid")
grid.parm("type").set(0)
grid.parm("orient").set(0)
grid.parmTuple("size").set((8, 8))
uv = geo.createNode("attribwrangle")
uv.setInput(0, grid)
uv.parm("snippet").set("v@uv=set(@P.x/8+0.5,@P.y/8+0.5,0);")
uv.setDisplayFlag(True)
uv.setRenderFlag(True)
camera = hou.node("/obj").createNode("cam", "cache_folder_camera")
camera.parm("tz").set(5)
camera.parm("projection").set(1)
camera.parm("orthowidth").set(4)
camera.parmTuple("res").set((8, 8))


def render(path, folder, *, auto, interactive=False, colorspace="data"):
    with ch.Session(
        device=args.device,
        width=8,
        height=8,
        samples=1,
        execution="sync",
        interactive=interactive,
        use_texture_cache=True,
        auto_texture_cache=auto,
        texture_cache_folder=str(folder),
        threads=1,
    ) as session:
        frame = session.wait(
            session.apply(
                dict(
                    geometry=[ch.geometry_request(geo, uv, material="surface")],
                    materials=[material(path, colorspace)],
                    camera_path=camera.path(),
                )
            )
        )
        return center(frame), session.status()


builder = ch.create_material(hou.node("/mat"), "cache_folder_surface", shader="emission")
texture = builder.createNode("cycles::image_texture::1", "file_image")
texture.parm("colorspace").set("data")
emission = next(node for node in builder.children() if node.type().name() == "cycles::emission::1")
emission.setNamedInput("color", texture, "color")
geo.parm("shop_materialpath").set(builder.path())
rop = hou.node("/out").createNode("cycles_ipr", "cache_folder_rop")
set_devices(rop, args.device)
rop.setParms(
    dict(
        source_mode="objects",
        objectroot="/obj",
        vobject=geo.name(),
        lights="",
        use_material_assignments=1,
        soppath=uv.path(),
        camera=camera.path(),
        materialpath="",
        resx=8,
        resy=8,
        samples=1,
        use_denoise=0,
        world_source="color",
    )
)


def press(name):
    rop.parm(name).pressButton()
    report = rop.cachedUserData("cycles_houdini.texture_cache")
    return report


wood = library / "wood" / "albedo.exr"
metal = library / "metal" / "albedo.exr"
write(wood, (0.25, 0.5, 0.75))
write(metal, (0.9, 0.1, 0.2))
texture.parm("filename").set(str(wood))
untouched = tree(library)
default = scene / "cycles_tx"

# 1. Default folder through the real buttons; the library is not touched at all.
assert rop.parm("texture_cache_folder").unexpandedString() == "$HIP/cycles_tx"
assert same(cache.cache_folder(rop), default), cache.cache_folder(rop)
generated = press("texture_cache_generate")
assert generated["generated"] and not generated["errors"], generated
assert all(same(Path(path).parent, default) for path in generated["generated"]), generated
assert all(Path(path).name.startswith("albedo.exr.0-") for path in generated["generated"]), generated
button_names = copies(default, "albedo.exr")
assert len(button_names) == 1, button_names
assert tree(library) == untouched, "The default cache folder must create nothing in or below the image folder"
cleared = press("texture_cache_clear")
assert sorted(map(str, cleared["cleared"])) == sorted(generated["generated"]) and not cleared["errors"], cleared
assert not copies(default, "albedo.exr") and default.is_dir()
checks.append("Default $HIP/cycles_tx: Generate and Clear use it; nothing is created in or below the image folder")

# 2. Auto Generate while rendering resolves the same folder through the ROP configuration (final render path).
rop.parm("auto_texture_cache").set(1)
configuration = native_scene.configuration(rop, interactive=False)
assert same(configuration[-1], default), configuration
with registry.session_from_configuration(configuration, interactive=False) as session:
    frame = session.wait(session.apply(native_scene.capture(rop)))
    assert np.allclose(center(frame), (0.25, 0.5, 0.75), rtol=0, atol=1e-4), center(frame)
assert copies(default, "albedo.exr") == button_names, (copies(default, "albedo.exr"), button_names)
assert tree(library) == untouched
checks.append("Auto Generate during a final render writes the same file as the Generate button")

# 3. SOHO evaluates the folder when it renders: a scene saved elsewhere ($HIP changed) uses its own folder.
moved = root / "scene-moved"
moved.mkdir()
hou.hipFile.setName(str(moved / "shot.hip"))
(root / "render").mkdir()
rop.parm("picture").set(str(root / "render" / "soho.$F4.exr"))
rop.render(frame_range=(1, 1, 1))
reader = OIIO.ImageInput.open(str(root / "render" / "soho.0001.exr"))
assert reader
spec = reader.spec()
image = reader.read_image(format=OIIO.FLOAT)
reader.close()
measured = [float(image[4, 4, spec.channelnames.index(channel)]) for channel in ("R", "G", "B")]
assert np.allclose(measured, (0.25, 0.5, 0.75), rtol=0, atol=1e-3), measured
assert copies(moved / "cycles_tx", "albedo.exr") == button_names, copies(moved / "cycles_tx", "albedo.exr")
assert tree(library) == untouched
hou.hipFile.setName(str(scene / "shot.hip"))
rop.parm("auto_texture_cache").set(0)
checks.append("A SOHO render evaluates $HIP/cycles_tx at render time on the rendering host")

# 4. A custom absolute folder (with a space), and a relative one taken relative to $HIP.
custom = root / "custom cache"
rop.parm("texture_cache_folder").set(custom.as_posix())
generated = press("texture_cache_generate")
assert generated["generated"] and all(same(Path(path).parent, custom) for path in generated["generated"])
cleared = press("texture_cache_clear")
assert len(cleared["cleared"]) == 1 and custom.is_dir() and not copies(custom, "albedo.exr"), cleared
rop.parm("texture_cache_folder").set("relative/tx")
assert same(cache.cache_folder(rop), scene / "relative" / "tx"), cache.cache_folder(rop)
assert tree(library) == untouched
checks.append("A custom absolute folder is used and kept; a relative entry is relative to $HIP")

# 5. Empty field: beside each image, in cycles_tx; Clear removes the copy and the emptied folder.
rop.parm("texture_cache_folder").set("")
generated = press("texture_cache_generate")
assert generated["generated"] and all(
    same(Path(path).parent, wood.parent / "cycles_tx") for path in generated["generated"]
), generated
cleared = press("texture_cache_clear")
assert len(cleared["cleared"]) == 1 and not cleared["errors"], cleared
assert tree(library) == untouched, "Clear removes the emptied cycles_tx folder beside the image"
rop.parm("texture_cache_folder").set("$HIP/cycles_tx")
checks.append("An empty field keeps copies beside the image in cycles_tx")

# 6. Two images with the same file name from two folders in one shared folder.
wood_items, metal_items = plan(wood, shared.as_posix()), plan(metal, shared.as_posix())
result = cache.generate(wood_items + metal_items, native.texture_cache_generate)
assert len(result["generated"]) == 2 and not result["errors"] and not result["skipped"], result
names = copies(shared, "albedo.exr")
assert len(names) == 2, names
wood_copy, metal_copy = Path(wood_items[0]["destination"]), Path(metal_items[0]["destination"])
assert np.allclose(tx_color(wood_copy), (0.25, 0.5, 0.75), atol=1e-3)
assert np.allclose(tx_color(metal_copy), (0.9, 0.1, 0.2), atol=1e-3)
checks.append("Equally named images from two folders get separate copies in a shared folder")

# 7. A changed image replaces its copy; the stale copy is never used, not even without Auto Generate.
marker = Path(str(wood_copy) + ".ch-cache").read_bytes()
stat = wood.stat()
write(wood, (0.1, 0.2, 0.3))
os.utime(wood, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
color, _ = render(wood, shared.as_posix(), auto=False)
assert np.allclose(color, (0.1, 0.2, 0.3), rtol=0, atol=1e-4), color
assert np.allclose(tx_color(wood_copy), (0.25, 0.5, 0.75), atol=1e-3), "Rendering without generation changed a copy"
color, _ = render(wood, shared.as_posix(), auto=True)
assert np.allclose(color, (0.1, 0.2, 0.3), rtol=0, atol=1e-4), color
assert copies(shared, "albedo.exr") == names, (copies(shared, "albedo.exr"), names)
assert np.allclose(tx_color(wood_copy), (0.1, 0.2, 0.3), atol=1e-3)
assert Path(str(wood_copy) + ".ch-cache").read_bytes() != marker
# The fresh copy is what rendering opens: new pixels with the same size and modification time are invisible.
stat = wood.stat()
write(wood, (0.6, 0.6, 0.6))
os.utime(wood, ns=(stat.st_atime_ns, stat.st_mtime_ns))
assert wood.stat().st_size == stat.st_size
color, _ = render(wood, shared.as_posix(), auto=False)
assert np.allclose(color, (0.1, 0.2, 0.3), rtol=0, atol=1e-4), color
write(wood, (0.1, 0.2, 0.3))
os.utime(wood, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
checks.append("A changed image replaces its copy in place; the stale copy is not read; a fresh copy is read")

# 8. A different colour or alpha treatment of the same image gives another file.
treatments = plan(wood, shared.as_posix(), alpha="associated") + plan(wood, shared.as_posix(), colorspace="auto")
result = cache.generate(treatments, native.texture_cache_generate)
assert len(result["generated"]) == 2 and not result["errors"], result
assert len({item["destination"] for item in wood_items + treatments}) == 3
assert len(copies(shared, "albedo.exr")) == 4
checks.append("Different alpha handling or input colour space of one image gives separate files")

# 9. Clear removes owned copies of these images only; foreign and unrelated files stay.
foreign = shared / ("albedo.exr.0-" + "F" * 32 + ".tx")
foreign.write_bytes(b"made by someone else")
unrelated = shared / "readme.txt"
unrelated.write_text("artist notes")
result = cache.clear(wood_items + metal_items + treatments)
assert len(result["cleared"]) == 4 and not result["errors"], result
# Equally named images do not report each other's copies; only the foreign file is skipped, once.
assert result["skipped"] == [str(foreign)], result
assert foreign.read_bytes() == b"made by someone else" and unrelated.read_text() == "artist notes"
assert sorted(path.name for path in shared.iterdir()) == sorted([foreign.name, unrelated.name])
checks.append("Clear removes only owned copies and leaves foreign files and the folder")
# A file without our marker at exactly the engine's name (as Blender would write it) is never read,
# replaced or removed.
blender_copy = Path(wood_items[0]["destination"])
blender_copy.write_bytes(b"written by another application")
for auto in (False, True):
    color, _ = render(wood, shared.as_posix(), auto=auto)
    assert np.allclose(color, (0.1, 0.2, 0.3), rtol=0, atol=1e-4), color
result = cache.generate(plan(wood, shared.as_posix()), native.texture_cache_generate)
assert str(blender_copy) in result["skipped"] and not result["generated"], result
assert str(blender_copy) in cache.clear(wood_items)["skipped"]
assert blender_copy.read_bytes() == b"written by another application"
blender_copy.unlink()
checks.append("A foreign file at the engine's name is not read, overwritten or removed")

# 10. Clear also removes owned copies of the earlier layout <image folder>/cycles_houdini/<revision>/.
old = wood.parent / "cycles_houdini"
owned_old = old / ("A" * 32) / ("albedo.exr.0-" + "B" * 32 + ".tx")
foreign_old = old / ("C" * 32) / ("albedo.exr.0-" + "D" * 32 + ".tx")
for path in (owned_old, foreign_old):
    path.parent.mkdir(parents=True)
    path.write_bytes(b"old generated texture " + path.name.encode())
# The version 1 marker exactly as earlier releases wrote it (upper-case hexadecimal).
Path(str(owned_old) + ".ch-cache").write_text(
    "cycles_houdini.generated_texture/1\n"
    + hashlib.md5(wood.as_posix().encode()).hexdigest().upper()
    + "\n"
    + hashlib.md5(owned_old.read_bytes()).hexdigest().upper()
    + "\n"
    + str(owned_old.stat().st_size)
    + "\n",
    encoding="ascii",
)
cleared = press("texture_cache_clear")
assert str(owned_old) in cleared["cleared"] and str(foreign_old) in cleared["skipped"], cleared
assert not owned_old.parent.exists() and foreign_old.is_file()
checks.append("Clear removes owned copies (version 1 markers) of the earlier layout and keeps foreign ones")
foreign_old.unlink()
foreign_old.parent.rmdir()
old.rmdir()

# 11. A folder that cannot be created: rendering uses the original image and names the folder.
blocker = root / "blocker"
blocker.write_text("a file where the cache folder's parent should be")
unwritable = (blocker / "cache").as_posix()
color, status = render(wood, unwritable, auto=True)
assert np.allclose(color, (0.1, 0.2, 0.3), rtol=0, atol=1e-4), color
warnings = [issue for issue in status["source_diagnostics"] if issue["code"] == "render.texture_cache_folder"]
assert warnings and same(warnings[0]["resource"], unwritable) and "blocker" in warnings[0]["message"], status
rop.parm("texture_cache_folder").set(unwritable)
generated = press("texture_cache_generate")
assert not generated["generated"] and any("blocker" in error["message"] for error in generated["errors"]), generated
rop.parm("texture_cache_folder").set("$HIP/cycles_tx")
checks.append("An unwritable folder is reported by name; rendering continues from the original image")

# 12. UDIM sets without Auto Generate stay with the stock loader: final renders load only the used tile,
# the stock loader opens the copies made here (shared folder and beside the images), and a stale copy of a
# tile (changed image, other OCIO configuration) is never read.
original_config, original_ocio = OCIO.GetCurrentConfig(), hou.getenv("OCIO")


def use_config(path):
    if path is None:
        hou.unsetenv("OCIO")
    else:
        hou.putenv("OCIO", str(path))
    hou.Color.reloadOCIO()
    ch.synchronize_color_configuration()


allocations = {}
for label, folder in (("shared", shared.as_posix()), ("beside", "")):
    udim = library / ("rock-" + label) / "rock.<UDIM>.exr"
    first = Path(str(udim).replace("<UDIM>", "1001"))
    write(first, (0.4, 0.3, 0.2))
    write(Path(str(udim).replace("<UDIM>", "1002")), (0.0, 1.0, 0.0), size=1024)
    for interactive in (False, True):
        color, status = render(udim, folder, auto=False, interactive=interactive)
        assert np.allclose(color, (0.4, 0.3, 0.2), rtol=0, atol=1e-4), color
        allocations[label + ("-interactive" if interactive else "-final")] = status["device_allocation_bytes"]
    # The unused 1024x1024 float tile alone is 16 MiB; only interactive renders load it.
    assert allocations[label + "-interactive"] - allocations[label + "-final"] > 12 * 1024 * 1024, allocations
    location = Path(folder) if folder else first.parent / "cycles_tx"
    assert not copies(location, "rock.1001.exr") and not copies(location, "rock.1002.exr")
    items = plan(udim, folder)
    result = cache.generate(items, native.texture_cache_generate)
    assert len(result["generated"]) == 2 and not result["errors"], result
    assert len(copies(location, "rock.1001.exr")) == len(copies(location, "rock.1002.exr")) == 1
    # New pixels with the same size and modification time: only the copy can still show the old colour.
    stat = first.stat()
    write(first, (0.7, 0.7, 0.7))
    os.utime(first, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert first.stat().st_size == stat.st_size
    color, _ = render(udim, folder, auto=False)
    assert np.allclose(color, (0.4, 0.3, 0.2), rtol=0, atol=1e-4), (label, color)
    # Another OCIO configuration with the same working space and names: the copy's name is unchanged, but its
    # marker records the configuration, so the image itself is read.
    extended = OCIO.Config.CreateFromStream(original_config.serialize())
    extended.setWorkingDir(original_config.getWorkingDir())
    extended.addColorSpace(OCIO.ColorSpace(name="Cache Folder Probe " + label, isData=True))
    profile = root / ("probe-" + label + ".ocio")
    profile.write_text(extended.serialize(), encoding="utf-8")
    try:
        use_config(profile)
        assert plan(udim, folder)[0]["destination"] == items[0]["destination"]
        color, _ = render(udim, folder, auto=False)
        assert np.allclose(color, (0.7, 0.7, 0.7), rtol=0, atol=1e-4), (label, color)
    finally:
        use_config(original_ocio)
    # A changed tile with a new modification time: its copy is stale and the image is read.
    write(first, (0.2, 0.9, 0.4))
    os.utime(first, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    color, _ = render(udim, folder, auto=False)
    assert np.allclose(color, (0.2, 0.9, 0.4), rtol=0, atol=1e-4), (label, color)
    result = cache.clear(items)
    assert len(result["cleared"]) == 2 and not result["errors"], result
checks.append("UDIM sets without Auto Generate: tile culling kept, own copies opened, stale tile copies not read")


# 13. Copies that are open elsewhere: a live interactive session (the Render View's registry and worker
# path) or another program. Clear and Generate report them as in use, in plain words, keep them with their
# markers and carry on with the rest; nothing is an error.
def held_by_other_program(path):
    """A separate process that keeps the file open without delete sharing, as another program would."""
    command = (
        "$f=[System.IO.File]::Open('" + str(path) + "','Open','Read','Read'); "
        "[Console]::Out.WriteLine('ready'); [Console]::Out.Flush(); Start-Sleep -Seconds 300"
    )
    holder = subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        stdout=subprocess.PIPE,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert holder.stdout.readline().strip() == "ready", "the holder process did not open the file"
    return holder


def press_report(name):
    report = press(name)
    return report, cache.summary(report), cache.details(report)


in_use_text = "in use and left in place (stop the render or close the program that uses these files, then press"
texture.parm("filename").set(str(wood))
rop.parm("auto_texture_cache").set(1)
entry = registry.for_rop(rop, native_scene.configuration(rop))
try:
    assert type(entry.session).__name__ == "WorkerSession", type(entry.session)
    frame = entry.session.wait(entry.session.apply(native_scene.capture(rop)))
    held = sorted(default.glob("albedo.exr.*.tx"))
    assert len(held) == 1, held
    report, message, lines = press_report("texture_cache_clear")
    assert report["in_use"] == [str(held[0])] and not report["cleared"] and not report["errors"], report
    assert message == (
        "Texture cache: 0 cleared; 1 " + in_use_text + " Clear again); 0 unowned or ineligible; 0 errors."
    ), message
    assert lines == [
        "In use by a render or another program, left in place:",
        "  " + held[0].name + "  (" + str(default) + ")",
    ]
    assert held[0].is_file() and Path(str(held[0]) + ".ch-cache").is_file()
    # The session keeps rendering; a changed image renders from the image itself.
    stat = wood.stat()
    write(wood, (0.3, 0.6, 0.9))
    os.utime(wood, ns=(stat.st_atime_ns, stat.st_mtime_ns + 3_000_000_000))
    frame = entry.session.wait(entry.session.apply(native_scene.capture(rop)))
    assert np.allclose(center(frame), (0.3, 0.6, 0.9), rtol=0, atol=1e-4), center(frame)
    live_warnings = [d for d in entry.session.status()["source_diagnostics"] if d["code"].startswith("render.texture")]
finally:
    entry.session.close(wait=True)
    registry.close_all()
report, message, lines = press_report("texture_cache_clear")
assert len(report["cleared"]) == 1 and not report["in_use"] and not report["errors"], report
assert not list(default.glob("albedo.exr.*"))
checks.append("A live interactive session's copies are reported in use, kept, and cleared once it is closed")

if os.name == "nt":
    items = plan(wood, shared.as_posix()) + plan(metal, shared.as_posix())
    assert not cache.generate(items, native.texture_cache_generate)["errors"]
    locked = Path(items[0]["destination"])
    holder = held_by_other_program(locked)
    try:
        report = cache.clear(items)
        assert report["in_use"] == [str(locked)] and len(report["cleared"]) == 1 and not report["errors"], report
        assert locked.is_file() and Path(str(locked) + ".ch-cache").is_file()
        assert in_use_text + " Clear again)" in cache.summary(report), cache.summary(report)
        # Generate with the locked copy outdated: it is reported in use; the other image is still made.
        assert not cache.generate(items[1:], native.texture_cache_generate)["errors"]
        stat = wood.stat()
        write(wood, (0.2, 0.4, 0.6))
        os.utime(wood, ns=(stat.st_atime_ns, stat.st_mtime_ns + 4_000_000_000))
        os.utime(metal, ns=(metal.stat().st_atime_ns, metal.stat().st_mtime_ns + 4_000_000_000))
        report = cache.generate(
            plan(wood, shared.as_posix()) + plan(metal, shared.as_posix()), native.texture_cache_generate
        )
        assert report["in_use"] == [str(locked)] and len(report["reused"]) == 1 and not report["errors"], report
        assert in_use_text + " Generate again)" in cache.summary(report), cache.summary(report)
        assert cache.details(report)[0] == "In use by a render or another program, left in place:"
        # Inside a render the outdated, locked copy falls back to the image and is named in a warning.
        color, status = render(wood, shared.as_posix(), auto=True)
        assert np.allclose(color, (0.2, 0.4, 0.6), rtol=0, atol=1e-4), color
        warnings = [d for d in status["source_diagnostics"] if d["code"] == "render.texture_cache_in_use"]
        assert len(warnings) == 1 and locked.name in warnings[0]["message"], status["source_diagnostics"]
    finally:
        holder.kill()
        holder.wait()
    report = cache.clear(items)
    assert len(report["cleared"]) == 2 and not report["in_use"] and not report["errors"], report
    checks.append("A file held by another program is reported in use by Clear, Generate and rendering")

report = dict(
    result="passed",
    device=args.device,
    checks=checks,
    allocations=allocations,
    live_warnings=live_warnings,
    folder=str(root),
)
report_path = args.report or root.parent / "report.json"
report_path.parent.mkdir(parents=True, exist_ok=True)
report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
