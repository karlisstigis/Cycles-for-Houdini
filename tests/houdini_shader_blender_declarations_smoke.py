# SPDX-License-Identifier: Apache-2.0
"""Shader defaults, ranges and layout against Blender's node declarations.

The reference table tests/fixtures/blender-bsdf-declarations.json is generated from Blender's node
declaration files by scripts/blender-bsdf-declarations.py (commit and file paths are in the table). The
5.3 line uses a table at Blender v5.3.0 (Principled, Glass and Metallic BSDF); the 5.4 line one at 6aed96fc
(the same plus OpenPBR BSDF). Every node in the table is checked; Glass and Metallic BSDF only for their
Thin Film inputs (CHECKED_INPUTS). Every artist-facing default must equal Blender's;
a Blender Boolean must be a checkbox; float slider ranges must equal Blender's min/max except the
differences listed in INTENDED, each with its reason. Blender's min/max are soft limits (they limit
dragging; any value can be typed), so every native range is a soft Houdini UI range: no input has a hard
range, and a typed value outside the range is kept and reaches the renderer unchanged. Any other difference
fails. OpenPBR BSDF, when present, also has Blender's groups, order, collapsed groups, link-only normals and
tangents, and the full Blender name in each help text.
"""

from support.paths import artifacts_root
import importlib.util
import json
import math
import os
from pathlib import Path

import hou
import cycles_houdini as ch
from cycles_houdini import _native

root = Path(os.environ["CYCLES_HOUDINI_SOURCE_ROOT"])
dest = artifacts_root() / "stage3/materials/blender-declarations"
dest.mkdir(parents=True, exist_ok=True)
table = json.loads((root / "tests/fixtures/blender-bsdf-declarations.json").read_text(encoding="utf-8"))
BLENDER_53 = "02f0899d78e374b63e7181d9061e1f7ab03419cc"  # v5.3.0, the main line's engine
BLENDER_54 = "6aed96fcc9ec136a00aca01c1ec9981a696d7065"  # 5.4 alpha, the trial line's engine
assert table["blender_commit"] in (BLENDER_53, BLENDER_54), table["blender_commit"]
line_53 = table["blender_commit"] == BLENDER_53
assert table["generator"] == "scripts/blender-bsdf-declarations.py"
spec = importlib.util.spec_from_file_location(
    "shader_help", root / "houdini/python3.13libs/cycles_houdini/materials/shader_help.py"
)
help_data = importlib.util.module_from_spec(spec)
spec.loader.exec_module(help_data)

# Intended differences from Blender's float ranges: (node, input) -> (native min, native max, reason).
# Blender's min/max are soft limits of a field without a proportional slider; a Houdini slider spans its
# range, so where Blender's soft maximum is far beyond practical values the slider keeps a practical span
# (larger values can be typed, and the help states Blender's soft limit).
INTENDED = {
    ("principled_bsdf", "ior"): (1.0, 3.0, "Blender's soft maximum 1000 is far beyond practical values"),
    ("principled_bsdf", "thin_film_ior"): (1.0, 3.0, "Blender's soft maximum 1000 is far beyond practical values"),
    ("principled_bsdf", "emission_strength"): (
        0.0,
        10.0,
        "Blender's soft maximum 1000000 is far beyond practical values",
    ),
    ("principled_bsdf", "thin_film_thickness"): (
        0.0,
        1000.0,
        "nanometres; Blender's soft maximum 100000 is far beyond practical values",
    ),
    ("glass_bsdf", "thin_film_thickness"): (
        0.0,
        1000.0,
        "nanometres; Blender's soft maximum 100000 is far beyond practical values",
    ),
    ("glass_bsdf", "thin_film_ior"): (1.0, 3.0, "Blender's soft maximum 1000 is far beyond practical values"),
    ("metallic_bsdf", "thin_film_thickness"): (
        0.0,
        1000.0,
        "nanometres; Blender's soft maximum 100000 is far beyond practical values",
    ),
    ("metallic_bsdf", "thin_film_ior"): (1.0, 3.0, "Blender's soft maximum 1000 is far beyond practical values"),
}
# Nodes checked only for some inputs (the others have no one-to-one Blender counterpart yet or are covered
# elsewhere): node -> checked input ids. Every other node in the table is checked completely.
CHECKED_INPUTS = {
    "glass_bsdf": {"thin_film_thickness", "thin_film_ior"},
    "metallic_bsdf": {"thin_film_thickness", "thin_film_ior"},
}
failures, checked = [], dict(defaults=0, ranges=0, link_only=0, intended=0)


def same(a, b):
    return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-7)


def fail(*parts):
    failures.append(" | ".join(str(p) for p in parts))


builder = ch.create_material(hou.node("/mat"), "blender_declarations")
nodes = {}
for kind, entry in table["nodes"].items():
    node = nodes[kind] = builder.createNode("cycles::" + kind + "::1", kind)
    node.updateParmStates()
    group = node.parmTemplateGroup()
    ports = node.inputNames()
    inputs = [
        i
        for i in entry["inputs"]
        if not i["gpu_internal"] and (kind not in CHECKED_INPUTS or i["id"] in CHECKED_INPUTS[kind])
    ]
    for item in inputs:
        sid = item["id"]
        if sid not in ports:
            fail(kind, sid, "no input port for this Blender input")
            continue
        template = group.find(sid)
        if item["link_only"]:
            checked["link_only"] += 1
            if template is not None and not (
                template.type() == hou.parmTemplateType.Label and node.parmTuple(sid).isHidden()
            ):
                fail(kind, sid, "link-only in Blender, but an editable parameter here")
            continue
        if template is None:
            fail(kind, sid, "no parameter")
            continue
        checked["defaults"] += 1
        default = item["default"]
        if item["type"] == "Bool":
            if template.type() != hou.parmTemplateType.Toggle:
                fail(kind, sid, "Blender Boolean is not a checkbox", template.type())
            native = template.defaultValue()
            native = native[0] if isinstance(native, tuple) else native
            if bool(native) != default:
                fail(kind, sid, "default", native, default)
            continue
        native = template.defaultValue()
        expected = default[:3] if isinstance(default, list) else [default]
        if len(native) != len(expected) or not all(same(a, b) for a, b in zip(native, expected)):
            fail(kind, sid, "default", native, expected)
        if item["type"] != "Float":
            continue  # Color and vector parameters keep Houdini's own slider spans.
        if template.minIsStrict() or template.maxIsStrict():
            fail(kind, sid, "hard range; Blender's limits are soft")
        native_range = (template.minValue(), template.maxValue())
        if (kind, sid) in INTENDED:
            checked["intended"] += 1
            low, high, reason = INTENDED[kind, sid]
            if not (same(native_range[0], low) and same(native_range[1], high)):
                fail(kind, sid, "intended range changed", native_range, "expected", (low, high), reason)
            if same(native_range[0], item["min"]) and same(native_range[1], item["max"]):
                fail(kind, sid, "now mirrors Blender: remove it from INTENDED")
            continue
        checked["ranges"] += 1
        if not (same(native_range[0], item["min"]) and same(native_range[1], item["max"])):
            fail(kind, sid, "range", native_range, (item["min"], item["max"]))
# No shader input of these nodes has a hard range (Blender's limits are soft).
for kind, node in nodes.items():
    for template in node.parmTemplateGroup().entries():
        stack = [template]
        while stack:
            t = stack.pop()
            if isinstance(t, hou.FolderParmTemplate):
                stack.extend(t.parmTemplates())
            elif hasattr(t, "minIsStrict") and (t.minIsStrict() or t.maxIsStrict()):
                fail(kind, t.name(), "hard range")
for node_kind, sid in INTENDED:
    if node_kind in table["nodes"] and not any(i["id"] == sid for i in table["nodes"][node_kind]["inputs"]):
        fail(node_kind, sid, "INTENDED names an input Blender does not have")
# Practical sliders state Blender's soft limit in the help.
for (node_kind, sid), (low, high, reason) in INTENDED.items():
    if node_kind in nodes and "far beyond" in reason:
        text, origin = help_data.parameter_description(node_kind, sid)
        if "Blender's soft limit is" not in text:
            fail(node_kind, sid, "help does not state Blender's soft limit", text)

# OpenPBR BSDF layout: Blender's groups in order, the same initially open groups, Blender's input order.
if "open_pbr_bsdf" in table["nodes"]:
    entry = table["nodes"]["open_pbr_bsdf"]
    node = nodes["open_pbr_bsdf"]
    blender_inputs = [i for i in entry["inputs"] if not i["gpu_internal"]]
    if list(node.inputNames()) != [i["id"] for i in blender_inputs]:
        fail("open_pbr_bsdf", "port order", node.inputNames())
    folders = [p for p in node.parmTemplateGroup().entries() if isinstance(p, hou.FolderParmTemplate)]
    if [f.label() for f in folders] != [p["name"] for p in entry["panels"]]:
        fail("open_pbr_bsdf", "groups", [f.label() for f in folders])
    for folder, panel in zip(folders, entry["panels"]):
        expanded = folder.tags().get("group_default") == "1"
        if folder.folderType() != hou.folderType.Collapsible or expanded == panel["default_closed"]:
            fail("open_pbr_bsdf", panel["name"], "collapsed state", folder.folderType(), folder.tags())
        members = [p.name() for p in folder.parmTemplates()]
        if members != [i["id"] for i in blender_inputs if i["panel"] == panel["name"]]:
            fail("open_pbr_bsdf", panel["name"], "members", members)
        for template in folder.parmTemplates():
            item = next(i for i in blender_inputs if i["id"] == template.name())
            if template.type() == hou.parmTemplateType.Label:
                continue  # link-only
            short = item["name"].removeprefix(panel["name"] + " ")
            if item["id"] == "transmission_dispersion_abbe_number":
                short = "Abbe Number"  # as Principled BSDF
            if item["id"] == "thin_film_thickness":
                short = "Thickness (µm)"  # OpenPBR uses micrometres, Principled BSDF nanometres
            if template.label() != short:
                fail("open_pbr_bsdf", item["id"], "label", template.label(), short)
            text, origin = help_data.parameter_description("open_pbr_bsdf", item["id"])
            if origin != "specific" or ("Blender input: " + item["name"] + ".") not in text:
                fail("open_pbr_bsdf", item["id"], "help lacks the Blender name", origin, text)
kinds = [kind for kind in ("principled_bsdf", "open_pbr_bsdf") if kind in nodes]
for kind in kinds:
    template = nodes[kind].parmTemplateGroup().find("transmission_dispersion_abbe_number")
    # Principled BSDF has native help on this control; OpenPBR BSDF uses the shared help table.
    native = template.help() if kind == "principled_bsdf" else ""
    text = help_data.parameter_description(kind, template.name(), native)[0]
    if line_53:
        # 5.3 engine: Abbe Number 0 still means no dispersion.
        if "zero disables dispersion" not in text:
            fail(kind, "Abbe Number help (5.3)", text)
    elif "near 0" not in text or "Dispersion Scale 0" not in text or "clamp" in text.lower():
        # Blender 5.4: a value near 0 disperses very strongly; Dispersion Scale 0 switches it off.
        fail(kind, "Abbe Number help", text)
# A typed Abbe value outside the slider is kept and reaches the renderer unchanged (as in Blender, whose
# limits are soft); a connected input stays a link.
for kind in kinds:
    probe = ch.create_material(hou.node("/mat"), "abbe_typed_" + kind, shader=kind)
    shader = probe.node("surface_shader")
    abbe = shader.parm("transmission_dispersion_abbe_number")
    for typed, expression in ((0.0, False), (150.0, False), (40.0, False), (0.0, True), (150.0, True)):
        if expression:
            abbe.setExpression(str(typed))  # as a stored value of an older scene
        else:
            abbe.deleteAllKeyframes()
            abbe.set(typed)
        graph = ch.material_graph(probe)
        gnode = next(n for n in graph["nodes"] if n["definition"] == "cycles/" + kind + "/1")
        if abbe.eval() != typed or gnode["parameters"].get("transmission_dispersion_abbe_number") != typed:
            fail(
                kind,
                "typed Abbe",
                typed,
                "expression" if expression else "value",
                "kept as",
                abbe.eval(),
                "renders as",
                gnode["parameters"].get("transmission_dispersion_abbe_number"),
            )
    abbe.deleteAllKeyframes()
    source = probe.createNode("cycles::value::1", "abbe_source")
    source.parm("value").set(0.0)
    shader.setNamedInput("transmission_dispersion_abbe_number", source, "value")
    graph = ch.material_graph(probe)
    gnode = next(n for n in graph["nodes"] if n["definition"] == "cycles/" + kind + "/1")
    linked = any(
        link["to"]["node"] == gnode["id"] and link["to"]["socket"] == "transmission_dispersion_abbe_number"
        for link in graph["links"]
    )
    if "transmission_dispersion_abbe_number" in gnode["parameters"] or not linked:
        fail(kind, "a connected Abbe Number must stay a link")
    probe.destroy()
# Thin film units: nanometres on Principled BSDF, micrometres on OpenPBR BSDF.
if "nanometres" not in help_data.parameter_description("principled_bsdf", "thin_film_thickness")[0]:
    fail("principled_bsdf", "thin film unit is not stated in the help")
if "open_pbr_bsdf" in nodes:
    if "micrometres" not in help_data.parameter_description("open_pbr_bsdf", "thin_film_thickness")[0]:
        fail("open_pbr_bsdf", "thin film unit is not stated in the help")
    # Blender: Subsurface Radius and Radius Scale are unused on thin-walled geometry.
    node = nodes["open_pbr_bsdf"]
    for walled in (1, 0, 1, 0):
        node.parm("geometry_thin_walled").set(walled)
        node.updateParmStates()
        activity = _native.vop_input_activity(node.sessionId(), hou.time())
        for sid in ("subsurface_radius", "subsurface_radius_scale"):
            if node.parmTuple(sid).isHidden() != bool(walled) or activity[sid] == bool(walled):
                fail(
                    "open_pbr_bsdf",
                    sid,
                    "thin-walled visibility",
                    walled,
                    node.parmTuple(sid).isHidden(),
                    activity[sid],
                )
        if activity["subsurface_weight"] is not True:
            fail("open_pbr_bsdf", "subsurface_weight hidden")

report = dict(
    result="failed" if failures else "passed",
    blender_commit=table["blender_commit"],
    checked=checked,
    intended={"/".join(k): dict(range=[v[0], v[1]], reason=v[2]) for k, v in INTENDED.items()},
    failures=failures,
)
(dest / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
assert not failures, failures
