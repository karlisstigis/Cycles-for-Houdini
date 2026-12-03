# SPDX-License-Identifier: Apache-2.0
"""Every native Cycles shader node against Blender's own node: dropdowns, checkboxes and shown sockets.

Reference: tests/fixtures/blender-shader-nodes.json (recorded from Blender, see its generator), correspondence and
deliberate differences: tests/fixtures/blender-shader-node-map.json. Differences that are known and not yet fixed are
listed in tests/fixtures/blender-shader-node-pending.json; the test fails on any other difference and on a listed
difference that no longer exists, so the list can only shrink.

    hython tests/houdini_shader_node_parity_smoke.py [--report <file>]
"""

import argparse
import json
import os
from pathlib import Path

import cycles_houdini as ch
import hou
from cycles_houdini import _native

parser = argparse.ArgumentParser()
parser.add_argument("--report", type=Path)
args = parser.parse_args()
root = Path(os.environ["CYCLES_HOUDINI_SOURCE_ROOT"])
fixtures = root / "tests/fixtures"
reference = json.loads((fixtures / "blender-shader-nodes.json").read_text(encoding="utf-8"))
mapping = json.loads((fixtures / "blender-shader-node-map.json").read_text(encoding="utf-8"))
pending = set(json.loads((fixtures / "blender-shader-node-pending.json").read_text(encoding="utf-8"))["pending"])
if args.report is None:
    from support.paths import artifacts_root

    args.report = artifacts_root() / "stage3/materials/blender-nodes/report.json"
args.report.parent.mkdir(parents=True, exist_ok=True)

SEPARATOR = "_separator_"
builders = {
    "material": ch.create_material(hou.node("/mat"), "blender_reference"),
    "world": ch.create_world_material(hou.node("/mat"), "blender_reference_world"),
    "light": ch.create_light_material(hou.node("/mat"), "blender_reference_light"),
}
differences = {}  # key -> list of details


def differ(key, **detail):
    differences.setdefault(key, [])
    if len(differences[key]) < 4:
        differences[key].append(detail)


def menu_entries(template):
    return list(zip(template.menuItems(), template.menuLabels()))


def create(kind, builder):
    parent = builders[builder]
    existing = [n for n in parent.children() if n.type().name() == "cycles::" + kind + "::1"]
    return existing[0] if existing else parent.createNode("cycles::" + kind + "::1")


def shown_inputs(node):
    node.updateParmStates()
    layout = _native.vop_connector_layout(node.sessionId())
    labels = dict(zip(node.inputNames(), node.inputLabels()))
    return [(e["name"], labels[e["name"]]) for e in layout if not e["group"]]


def shown_outputs(node):
    count = _native.vop_visible_outputs(node.sessionId())
    return list(zip(node.outputNames(), node.outputLabels()))[:count]


compared_states = 0
compared_nodes = []
mapped_types = set()
for blender_type, entry in mapping["nodes"].items():
    blender = reference["nodes"][blender_type]
    kind = entry["houdini"]
    mapped_types.add("cycles::" + kind + "::1")
    allow = entry.get("allow", {})
    builder = entry.get("builder", "material")
    try:
        node = create(kind, builder)
    except hou.OperationFailed as error:
        differ(blender_type + " node", error=str(error))
        continue
    compared_nodes.append(blender_type)
    templates = {t.name(): t for t in node.parmTemplateGroup().entriesWithoutFolders()}
    # Dropdowns.
    tokens = {}
    for prop, data in blender["enums"].items():
        parm_name = entry["enums"].get(prop)
        if parm_name is None:
            if prop not in allow.get("missing_menus", {}):
                differ(blender_type + " menu_missing " + prop, blender=data["label"])
            continue
        template = templates.get(parm_name)
        if template is None or not template.menuItems():
            differ(blender_type + " menu_missing " + prop, houdini=parm_name)
            continue
        exceptions = entry.get("tokens", {}).get(prop, {})
        tokens[prop] = {item: exceptions.get(item, item.lower()) for item, _ in data["items"]}
        missing = allow.get("missing_options", {}).get(prop, {})
        if template.label() != data["label"]:
            differ(blender_type + " menu_label " + prop, houdini=template.label(), blender=data["label"])
        expected = [(tokens[prop][i], label) for i, label in data["items"] if i not in missing]
        actual = [(t, label) for t, label in menu_entries(template) if t != SEPARATOR]
        if actual != expected:
            differ(blender_type + " menu_options " + prop, houdini=actual, blender=expected)
        else:
            # Section breaks: Blender's headings and separators become one break before the next option.
            breaks, pending_break = [], False
            for item, _ in data["menu"]:
                if not item:
                    pending_break = True
                elif item not in missing:
                    breaks.append(pending_break and bool(breaks))
                    pending_break = False
            actual_breaks, pending_break = [], False
            for token, _ in menu_entries(template):
                if token == SEPARATOR:
                    pending_break = True
                else:
                    actual_breaks.append(pending_break and bool(actual_breaks))
                    pending_break = False
            if data["menu"] and actual_breaks != breaks:
                differ(blender_type + " menu_breaks " + prop, houdini=actual_breaks, blender=breaks)
        default = node.parm(parm_name).evalAsString()
        if default != tokens[prop].get(data["default"]):
            differ(blender_type + " menu_default " + prop, houdini=default, blender=data["default"])
    mapped_menus = set(entry["enums"].values())
    for name, template in templates.items():
        if template.isHidden() or name in mapped_menus or name in allow.get("extra_menus", {}):
            continue
        if template.type() == hou.parmTemplateType.Menu or (
            template.type() == hou.parmTemplateType.String
            and template.menuItems()
            and template.menuType() != hou.menuType.StringReplace
        ):
            differ(blender_type + " menu_extra " + name, items=list(template.menuItems()))
    # Checkboxes.
    for prop, data in blender["bools"].items():
        parm_name = entry["bools"].get(prop)
        if parm_name is None:
            if prop not in allow.get("missing_checkboxes", {}):
                differ(blender_type + " checkbox_missing " + prop, blender=data["label"])
            continue
        template = templates.get(parm_name)
        if template is None or template.type() != hou.parmTemplateType.Toggle:
            differ(blender_type + " checkbox_missing " + prop, houdini=parm_name)
            continue
        if template.label() != data["label"]:
            differ(blender_type + " checkbox_label " + prop, houdini=template.label(), blender=data["label"])
    # Checkboxes Blender's node does not have (inputs Blender has as sockets are compared below).
    known = set(entry["bools"].values()) | set(entry["inputs"].values())
    for name, template in templates.items():
        if template.type() != hou.parmTemplateType.Toggle or template.isHidden():
            continue
        if name not in known and name not in allow.get("extra_checkboxes", {}):
            differ(blender_type + " checkbox_extra " + name, label=template.label())
    # Shown sockets for every recorded combination.
    for state in blender["states"]:
        settings = {}
        for prop, value in state["settings"].items():
            if prop in blender["enums"]:
                parm_name = entry["enums"].get(prop)
                token = tokens.get(prop, {}).get(value)
                if parm_name is None or token is None or value in allow.get("missing_options", {}).get(prop, {}):
                    settings = None
                    break
                settings[parm_name] = token
            else:
                parm_name = entry["bools"].get(prop)
                if parm_name is None or node.parm(parm_name) is None:
                    continue
                settings[parm_name] = int(value)
        if settings is None:
            continue
        fresh = node.parent().createNode(node.type().name())
        try:
            for name, value in settings.items():
                fresh.parm(name).set(value)
        except (AttributeError, hou.Error) as error:
            differ(blender_type + " settings", settings=settings, error=str(error))
            fresh.destroy()
            continue
        compared_states += 1
        where = dict(state["settings"])
        for direction, actual, extra_key, missing_key in (
            ("inputs", shown_inputs(fresh), "extra_inputs", "missing_inputs"),
            ("outputs", shown_outputs(fresh), "extra_outputs", "missing_outputs"),
        ):
            names = entry[direction]
            expected, unmapped = [], []
            for identifier, label in state[direction]:
                if identifier in allow.get(missing_key, {}):
                    continue
                if names.get(identifier) is None:
                    unmapped.append(identifier)
                else:
                    expected.append((names[identifier], label))
            actual = [(n, label) for n, label in actual if n not in allow.get(extra_key, {})]
            if unmapped or [n for n, _ in actual] != [n for n, _ in expected]:
                differ(
                    blender_type + " " + direction,
                    settings=where,
                    houdini=[n for n, _ in actual],
                    blender=[n for n, _ in expected] + unmapped,
                )
            elif actual != expected:
                differ(
                    blender_type + " " + direction[:-1] + "_labels", settings=where, houdini=actual, blender=expected
                )
        fresh.destroy()

# Every Cycles node type is compared with Blender or is one of the project's own nodes.
own = mapping["houdini_only"]
for type_name in hou.vopNodeTypeCategory().nodeTypes():
    if type_name.startswith("cycles::") and type_name not in mapped_types and type_name not in own:
        differ("houdini_node_unmapped " + type_name)

found = set(differences)
report = dict(
    result="passed" if found == pending else "failed",
    blender_version=reference["blender_version"],
    nodes=len(compared_nodes),
    states=compared_states,
    differences=differences,
    new=sorted(found - pending),
    fixed_but_still_listed=sorted(pending - found),
)
args.report.write_text(json.dumps(report, indent=1), encoding="utf-8")
print(json.dumps(dict(result=report["result"], nodes=report["nodes"], states=compared_states, differences=len(found))))
assert not report["new"], ("Differences from Blender not in the pending list", report["new"])
assert not report["fixed_but_still_listed"], ("Fixed: remove from the pending list", report["fixed_but_still_listed"])
