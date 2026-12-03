# SPDX-License-Identifier: Apache-2.0
"""Independent Blender availability reference, native folders and rendered edits."""

from support.paths import artifacts_root
import argparse, json, os
from pathlib import Path
import hou
import numpy as np
import cycles_houdini as ch
from cycles_houdini import _native, network_preview
from shader_bypass_preview_fixture import Fixture

parser = argparse.ArgumentParser()
parser.add_argument("--device", default="CPU")
args = parser.parse_args()
root = Path(os.environ["CYCLES_HOUDINI_SOURCE_ROOT"])
dest = artifacts_root() / "stage3/materials/layout"
dest.mkdir(parents=True, exist_ok=True)
reference = json.loads((root / "tests/fixtures/blender-shader-layouts.json").read_text())
builder = ch.create_material(hou.node("/mat"), "availability_reference")
nodes = {}
checked = 0
for variant in reference["variants"]:
    kind = variant["kind"]
    node = nodes.get(kind)
    if node is None:
        node = nodes[kind] = builder.createNode("cycles::" + kind + "::1", kind)
    node.setParms(variant["settings"])
    node.updateParmStates()
    expected = set(variant["active_inputs"])
    layout = _native.vop_connector_layout(node.sessionId())
    drawn = {entry["name"] for entry in layout if not entry["group"]}
    # Map Range Clamp is a checkbox without a connector, as in Blender (still in use, see below).
    connectors = expected - {"clamp"} if kind == "map_range" else expected
    assert drawn == connectors, (kind, variant["settings"], connectors, layout)
    activity = _native.vop_input_activity(node.sessionId(), hou.time())
    for name in node.inputNames():
        assert activity[name] == (name in expected), (kind, name, activity)
        parm = node.parmTuple(name)
        if parm is not None:
            if parm.parmTemplate().type() == hou.parmTemplateType.Label:
                assert parm.isHidden(), (kind, name)
            else:
                assert parm.isHidden() == (name not in expected), (kind, variant["settings"], name, parm.isHidden())
    checked += 1

panels = {
    "principled_bsdf": {
        "Diffuse": ["diffuse_roughness"],
        "Subsurface": [
            "subsurface_method",
            "subsurface_weight",
            "subsurface_radius",
            "subsurface_scale",
            "subsurface_ior",
            "subsurface_anisotropy",
        ],
        "Specular": [
            "distribution",
            "specular_ior_level",
            "specular_tint",
            "anisotropic",
            "anisotropic_rotation",
            "tangent",
        ],
        "Transmission": [
            "transmission_weight",
            "transmission_dispersion_scale",
            "transmission_dispersion_abbe_number",
        ],
        "Coat": ["coat_weight", "coat_roughness", "coat_ior", "coat_tint", "coat_normal"],
        "Sheen": ["sheen_weight", "sheen_roughness", "sheen_tint"],
        "Emission": ["emission_color", "emission_strength"],
        "Thin Film": ["thin_film_thickness", "thin_film_ior"],
    },
    "glass_bsdf": {"Thin Film": ["thin_film_thickness", "thin_film_ior"]},
    "metallic_bsdf": {"Thin Film": ["thin_film_thickness", "thin_film_ior"]},
    "volume_coefficients": {
        "Absorption": ["absorption_coeffs"],
        "Scatter": ["phase", "scatter_coeffs", "anisotropy", "IOR", "backscatter", "alpha", "diameter"],
        "Emission": ["emission_coeffs"],
    },
}
for kind, expected in panels.items():
    node = nodes.get(kind) or builder.createNode("cycles::" + kind + "::1", kind)
    folders = [p for p in node.parmTemplateGroup().entries() if isinstance(p, hou.FolderParmTemplate)]
    if folders and folders[0].label() == "Surface":
        assert folders[0].folderType() == hou.folderType.Simple
        groups = [p["label"] for p in _native.vop_connector_layout(node.sessionId()) if p["group"]]
        assert groups[0] == "Surface" and "Other" not in groups, (kind, groups)
        folders = folders[1:]
    assert [p.label() for p in folders] == list(expected), (kind, folders)
    for p in folders:
        assert p.folderType() == hou.folderType.Collapsible, (kind, p)
        assert [s.name() for s in p.parmTemplates()] == expected[p.label()], (kind, p)
    if kind == "principled_bsdf":
        surface = node.parmTemplateGroup().entries()[0]
        assert surface.parmTemplates()[0].name() == "base_color"
        drawn = [p["name"] for p in _native.vop_connector_layout(node.sessionId()) if not p["group"]]
        assert drawn[:7] == ["base_color", "metallic", "roughness", "ior", "alpha", "thin_wall", "normal"], drawn
        assert node.parm("subsurface_weight").parmTemplate().label() == "Weight"
        assert node.parm("coat_roughness").parmTemplate().label() == "Roughness"

checks = []
f = Fixture(args.device)
vector = f.builder.createNode("cycles::vector_math::1", "adaptive_vector")
vector.setNamedInput("vector1", f.color, "color")
vector.setNamedInput("vector2", f.texture, "color")
vector.parmTuple("vector3").set((0.13, 0.17, 0.19))
vector.parm("scale").set(2.0)
f.texture.parm("filename").set(str(dest / "missing-dormant.exr"))
first = True
conversions = None
with ch.Session(
    device=args.device, width=64, height=64, samples=8, threads=2, collect_diagnostics=True, use_texture_cache=False
) as session:

    def render(expected, name, warning=False, at_time=None):
        global first, conversions
        graph = ch.material_graph(f.builder, at_time=at_time)
        update = dict(materials=[dict(key="surface", kind="graph", graph=graph)])
        if first:
            update.update(
                geometry=[ch.geometry_request(f.geo, f.sop, material="surface")],
                camera_path=f.camera.path(),
                background=(0, 0, 0),
            )
            first = False
        frame = session.wait(session.apply(update, at_time=at_time))
        status = session.status()
        assert not status["error"] and status["state"] == "complete", status
        assert bool(status["source_diagnostics"]) == warning, status["source_diagnostics"]
        if conversions is None:
            conversions = status["geometry_conversions"]
        assert status["geometry_conversions"] == conversions, status
        assert status["render_device_ids"] == [args.device], status
        measured = f.measure(frame).tolist()
        if expected is not None:
            f.expect(frame, expected)
        checks.append(dict(name=name, measured=measured, diagnostics=status["source_diagnostics"]))
        return graph

    vector.parm("math_type").set("scale")
    network_preview.connect_to_output(vector)
    graph = render((0.4, 0.8, 1.6), "Scale ignores broken texture on its inactive second vector")
    assert not any(n["definition"] == "cycles/image_texture/1" for n in graph["nodes"])
    assert vector.input(1) == f.texture and vector.inputNames().index("scale") == 3
    vector.parm("math_type").set("round")
    render((0, 0, 1), "Round shows one vector and preserves dormant inputs")
    vector.parm("math_type").set("multiply")
    render(None, "Multiply restores its saved second vector and local diagnostic", True)
    f.texture.parm("filename").set(f.image((0.5, 0.25, 0.125, 1)))
    render((0.1, 0.1, 0.1), "Repairing the second vector restores multiplication")
    vector.parm("math_type").set("scale")
    render((0.4, 0.8, 1.6), "Switching back restores the saved Scale value")
    # Hidden scalar parameters are not translated either, including malformed
    # values which would otherwise trip strict engine graph validation.
    f.math.parm("math_type").set("sine")
    f.math.setNamedInput("value2", f.texture, "color")
    f.math.parm("value3").set(float("nan"))
    f.output.setNamedInput("surface", f.math, "value")
    f.texture.parm("filename").set(str(dest / "another-missing.exr"))
    graph = render((np.sin(0.3),) * 3, "Unary Math ignores dormant links and invalid unused values")
    math = next(n for n in graph["nodes"] if n["definition"] == "cycles/math/1")
    assert "value2" not in math["parameters"] and "value3" not in math["parameters"]
    # A broken subnet on an inactive input must also stay unreachable.
    from cycles_houdini.materials import create_connector

    foreign = ch.create_subnet(f.builder, "irrelevant_broken_subnet")
    create_connector(foreign, "broken", kind="output", type="vector")
    vector.setNamedInput("vector3", foreign, "broken")
    vector.parm("math_type").set("scale")
    network_preview.connect_to_output(vector)
    render((0.4, 0.8, 1.6), "Inactive operation branch does not validate a broken subnet")
    vector.setInput(2, None)
    remap = f.builder.createNode("cycles::map_range::1", "adaptive_range")
    # The default this test was written for (new nodes now take Blender's).
    remap.setParms(dict(clamp=0))
    remap.setParms(dict(range_type="linear", value=0.25))
    remap.setNamedInput("steps", f.texture, "alpha")
    f.output.setNamedInput("surface", remap, "result")
    render((0.25,) * 3, "Linear Map Range ignores a broken Steps input")
    remap.parm("range_type").set("stepped")
    render(None, "Stepped exposes its retained Steps input and diagnostic", True)
    f.texture.parm("filename").set(f.image((0.5, 0.25, 0.125, 4)))
    render((0.25,) * 3, "Repairing Steps restores the stepped remap")
    # One Map Range for floats and vectors, as in Blender: Data Type Vector renders the vector engine node
    # through the same ports, with the vector values of its own parameters.
    vector_range = f.builder.createNode("cycles::map_range::1", "vector_range")
    vector_range.setParms(dict(data_type="vector", range_type="linear"))
    vector_range.parmTuple("to_max_vector").set((2, 3, 4))
    vector_range.setNamedInput("value", f.color, "color")
    value_index = vector_range.inputIndex("value")
    assert vector_range.inputDataTypes()[value_index] == "vector" and vector_range.outputDataTypes() == ("vector",)
    assert vector_range.inputLabels()[value_index] == "Vector" and vector_range.outputLabels() == ("Vector",)
    vector_range.updateParmStates()
    assert vector_range.parm("value").isHidden() and not vector_range.parmTuple("to_max_vector").isHidden()
    f.output.setNamedInput("surface", vector_range, "result")
    graph = render((0.4, 1.2, 3.2), "Map Range with Data Type Vector")
    lowered = next(n for n in graph["nodes"] if n["definition"] == "cycles/vector_map_range/1")
    assert tuple(lowered["parameters"]["to_max"]) == (2, 3, 4) and lowered["parameters"]["use_clamp"] is True
    assert any(link["to"] == dict(node=lowered["id"], socket="vector") for link in graph["links"])
    assert hou.nodeType(hou.vopNodeTypeCategory(), "cycles::vector_map_range::1").hidden()
    vector_range.destroy()
    f.output.setNamedInput("surface", remap, "result")
    # Inactive texture coordinate dependencies must not cause UV recovery or
    # invoke a deleted image from a dimension the node does not use.
    noise = f.builder.createNode("cycles::noise_texture::1", "dimension_noise")
    # The default this test was written for (new nodes now take Blender's).
    noise.setParms(dict(scale=1.0))
    noise.setNamedInput("vector", f.texture, "color")
    noise.setParms(dict(dimensions="1D", w=0.37, type="fBM"))
    f.texture.parm("filename").set(str(dest / "missing-coordinate.exr"))
    f.output.setNamedInput("surface", noise, "fac")
    graph = render(None, "1D noise ignores its inactive Vector source")
    assert not any(n["definition"] == "cycles/image_texture/1" for n in graph["nodes"])
    noise.parm("dimensions").set("3D")
    render(None, "3D noise restores the Vector dependency", True)
    f.texture.parm("filename").set(f.image((0.5, 0.25, 0.125, 1)))
    render(None, "Coordinate repair clears the warning")
    hou.setFrame(1)
    vector.parm("math_type").setExpression('ifs($F < 2,"scale","multiply")', hou.exprLanguage.Hscript)
    f.output.setNamedInput("surface", vector, "vector")
    graph = render(
        (0.4, 0.8, 1.6), "Animated operation at frame one ignores its dormant image", at_time=hou.frameToTime(1)
    )
    assert not any(n["definition"] == "cycles/image_texture/1" for n in graph["nodes"])
    graph = render(
        (0.1, 0.1, 0.1),
        "Explicit frame two evaluates operation availability at render time",
        at_time=hou.frameToTime(2),
    )
    assert any(n["definition"] == "cycles/image_texture/1" for n in graph["nodes"]) and hou.frame() == 1

# HIP persistence keeps parameter names, animation and dormant connection IDs.
vector.parm("math_type").set("round")
path = vector.path()
texture_path = f.texture.path()
hip = dest / "shader-layout.hiplc"
hou.hipFile.save(str(hip))
hou.hipFile.load(str(hip), suppress_save_prompt=True, ignore_load_warnings=True)
vector = hou.node(path)
assert vector.input(1).path() == texture_path and not vector.isInputVisible("vector2")
assert vector.evalParm("scale") == 2 and tuple(vector.parmTuple("vector3").eval()) == (0.13, 0.17, 0.19)
vector.parm("math_type").set("multiply")
assert vector.isInputVisible("vector2")

# Outputs follow the options as in Blender. Wires stay on their named output while it exists; a wire
# on an output the new option does not have is taken off and remembered, and comes back with it.
outputs_builder = ch.create_material(hou.node("/mat"), "output_options")


def shown(node):
    return node.outputNames()[: _native.vop_visible_outputs(node.sessionId())]


def source(node, name):
    index = node.inputIndex(name)
    connection = next((c for c in node.inputConnections() if c.inputIndex() == index), None)
    return (
        None
        if connection is None
        else (connection.inputNode().name(), connection.inputNode().outputNames()[connection.outputIndex()])
    )


voronoi = outputs_builder.createNode("cycles::voronoi_texture::1", "cells")
voronoi.setParms(dict(dimensions="4D", feature="f1"))
assert shown(voronoi) == ("distance", "color", "position", "w"), shown(voronoi)
sinks = {}
for output in ("distance", "color", "position", "w"):
    kind = "math" if output in ("distance", "w") else "vector_math"
    sink = outputs_builder.createNode("cycles::" + kind + "::1", "sink_" + output)
    sink.setNamedInput("value1" if kind == "math" else "vector1", voronoi, output)
    sinks[output] = (sink, "value1" if kind == "math" else "vector1")


def attached():
    return {output: source(*sink) for output, sink in sinks.items()}


steps = [
    (dict(dimensions="3D"), ("distance", "color", "position"), ("distance", "color", "position")),
    (dict(dimensions="1D"), ("distance", "color", "w"), ("distance", "color", "w")),
    (dict(feature="n_sphere_radius"), ("radius",), ()),
    (dict(feature="distance_to_edge"), ("distance",), ("distance",)),
    (
        dict(dimensions="4D", feature="f1"),
        ("distance", "color", "position", "w"),
        ("distance", "color", "position", "w"),
    ),
]
for settings, outputs, connected in steps:
    voronoi.setParms(settings)
    assert shown(voronoi) == outputs, (settings, shown(voronoi))
    now = attached()
    for output, wire in now.items():
        expected = ("cells", output) if output in connected else None
        assert wire == expected, (settings, output, wire)
    # The render reads what the wires show.
    outputs_builder.node("surface_shader").setNamedInput("roughness", sinks["w"][0], "value")
    graph = ch.material_graph(outputs_builder)
    cells = voronoi.userData("cycles_graph_id")
    links = {(link["from"]["socket"], link["to"]["socket"]) for link in graph["links"] if link["from"]["node"] == cells}
    assert (("w", "value1") in links) == ("w" in connected), (settings, links)
checks.append(dict(name="Voronoi wires follow their outputs and come back with them", steps=len(steps)))
# A remembered wire does not replace a wire the artist made meanwhile.
voronoi.setParms(dict(dimensions="3D"))
other = outputs_builder.createNode("cycles::value::1", "artist_value")
sinks["w"][0].setNamedInput("value1", other, "value")
voronoi.setParms(dict(dimensions="4D"))
assert source(*sinks["w"]) == ("artist_value", "value")
sinks["w"][0].setNamedInput("value1", voronoi, "w")
# Undo of the option brings the wires back; Redo takes them off again.
undo = hou.undos.areEnabled()
if undo:
    with hou.undos.group("Change Voronoi feature"):
        voronoi.parm("feature").set("n_sphere_radius")
    assert all(wire is None for wire in attached().values())
    hou.undos.performUndo()
    assert voronoi.evalParm("feature") == "f1" and attached() == {o: ("cells", o) for o in sinks}, attached()
    hou.undos.performRedo()
    assert voronoi.evalParm("feature") == "n_sphere_radius" and all(w is None for w in attached().values())
    voronoi.parm("feature").set("f1")
    checks.append(dict(name="Undo and Redo of the option restore and retire the wires"))
else:
    checks.append(dict(name="Undo and Redo of the option", untested="undo is disabled in this session"))
# Remembered wires are saved with the scene.
voronoi.parm("feature").set("n_sphere_radius")
sink_paths = {o: (s.path(), name) for o, (s, name) in sinks.items()}
outputs_hip = dest / "output-options.hiplc"
hou.hipFile.save(str(outputs_hip))
hou.hipFile.load(str(outputs_hip), suppress_save_prompt=True, ignore_load_warnings=True)
voronoi = hou.node("/mat/output_options/cells")
sinks = {o: (hou.node(path), name) for o, (path, name) in sink_paths.items()}
outputs_builder = hou.node("/mat/output_options")
assert all(wire is None for wire in attached().values())
voronoi.parm("feature").set("f1")
assert attached() == {o: ("cells", o) for o in sinks}, attached()
# A scene saved with outputs in another place (1D: W third, Position remembered) loads as saved,
# also beside a Voronoi Texture with the outputs in their first places.
voronoi.parm("dimensions").set("1D")
outputs_builder.createNode("cycles::voronoi_texture::1", "cells_3d")
hou.hipFile.save(str(outputs_hip))
hou.hipFile.load(str(outputs_hip), suppress_save_prompt=True, ignore_load_warnings=True)
voronoi = hou.node("/mat/output_options/cells")
sinks = {o: (hou.node(path), name) for o, (path, name) in sink_paths.items()}
outputs_builder = hou.node("/mat/output_options")
assert shown(voronoi) == ("distance", "color", "w")
assert attached() == dict(distance=("cells", "distance"), color=("cells", "color"), position=None, w=("cells", "w"))
voronoi.parm("dimensions").set("4D")
assert attached() == {o: ("cells", o) for o in sinks}, attached()
checks.append(dict(name="Remembered wires and moved outputs survive a save and load"))
# Vector Math: one output, Vector or Value.
vm = outputs_builder.createNode("cycles::vector_math::1", "ops")
vm.parm("math_type").set("add")
assert shown(vm) == ("vector",)
to_vector = outputs_builder.createNode("cycles::separate_xyz::1", "to_vector")
to_vector.setNamedInput("vector", vm, "vector")
vm.parm("math_type").set("dot_product")
assert shown(vm) == ("value",) and source(to_vector, "vector") is None
to_value = outputs_builder.createNode("cycles::math::1", "to_value")
to_value.setNamedInput("value1", vm, "value")
vm.parm("math_type").set("cross_product")
assert source(to_vector, "vector") == ("ops", "vector") and source(to_value, "value1") is None
vm.parm("math_type").set("length")
assert source(to_vector, "vector") is None and source(to_value, "value1") == ("ops", "value")
checks.append(dict(name="Vector Math shows one output and its wires follow"))
report = dict(
    result="passed",
    device=args.device,
    blender_version=reference["blender_version"],
    blender_commit=reference["blender_commit"],
    availability_variants=checked,
    panels=sum(map(len, panels.values())),
    checks=checks,
    hip=str(hip),
    scope="Native connector/pane state against Blender factory availability, independent rendered values, dormant branch recovery and HIP reload. GUI interaction and physical display are separate.",
)
(dest / "report.json").write_text(json.dumps(report, indent=2))
print(json.dumps(dict(result="passed", variants=checked, checks=len(checks), undo=undo)))
