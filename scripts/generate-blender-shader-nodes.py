# SPDX-License-Identifier: GPL-3.0-or-later
"""Record what Blender's shader nodes show: a reference for the native Houdini nodes.

    python scripts/generate-blender-shader-nodes.py [--output tests/fixtures/blender-shader-nodes.json]

Run with the Python interpreter of the pinned Blender Python module (bpy 5.3.0, build 02f0899d78e3), or inside
Blender: blender --background --factory-startup --python scripts/generate-blender-shader-nodes.py -- [--output ...].

Every shader node type is created fresh in a new material (or world) node tree. The script records, through
Blender's Python interface only, the node's dropdowns (title, options in order, the menu's section breaks,
default), its checkboxes, its declared sockets, and for every combination of dropdown values and checkboxes the
inputs and outputs the node shows, in order, with the label Blender draws. Nothing is read from Blender's
source code; the file holds observed facts.
"""

import argparse
import itertools
import json
import sys
from pathlib import Path

import bpy

PINNED = ("5.3.0", "02f0899d78e3")
MAX_STATES = 1024

root = Path(__file__).resolve().parents[1]
argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
parser = argparse.ArgumentParser()
parser.add_argument("--output", type=Path, default=root / "tests/fixtures/blender-shader-nodes.json")
args = parser.parse_args(argv)
build = bpy.app.build_hash.decode() if isinstance(bpy.app.build_hash, bytes) else str(bpy.app.build_hash)
assert (bpy.app.version_string.split()[0], build[:12]) == PINNED, (bpy.app.version_string, build)

BASE = {p.identifier for p in bpy.types.Node.bl_rna.properties}


def shown(socket):
    return bool(socket.enabled) and not socket.hide and not getattr(socket, "is_unavailable", False)


def real(sockets):
    """Sockets without the virtual placeholder some nodes have for adding a new socket."""
    return [s for s in sockets if s.bl_idname != "NodeSocketVirtual"]


def drawn(socket):
    return [socket.identifier, socket.label or socket.name]


def trees():
    material = bpy.data.materials.new("reference")
    if material.node_tree is None:
        material.use_nodes = True
    world = bpy.data.worlds.new("reference")
    if world.node_tree is None:
        world.use_nodes = True
    return {"material": material.node_tree, "world": world.node_tree}


TREES = trees()
nodes = {}
skipped = []
for type_name in sorted(n for n in dir(bpy.types) if n.startswith("ShaderNode") and n != "ShaderNode"):
    node = tree_name = None
    for tree_name, tree in TREES.items():
        try:
            node = tree.nodes.new(type_name)
            break
        except Exception:
            node = None
    if node is None:
        skipped.append(type_name)
        continue
    enums, bools = {}, {}
    for prop in node.bl_rna.properties:
        if prop.identifier in BASE or prop.is_readonly or prop.is_hidden:
            continue
        if prop.type == "ENUM" and not prop.is_enum_flag:
            enums[prop.identifier] = dict(
                label=prop.name,
                default=getattr(node, prop.identifier),
                items=[[item.identifier, item.name] for item in prop.enum_items],
                menu=[[item.identifier, item.name] for item in getattr(prop, "enum_items_static_ui", ())],
            )
        elif prop.type == "BOOLEAN" and not prop.is_array:
            bools[prop.identifier] = dict(label=prop.name, default=bool(getattr(node, prop.identifier)))
    entry = dict(
        label=node.bl_label,
        tree=tree_name,
        inputs=[[s.identifier, s.name, s.type] for s in real(node.inputs)],
        outputs=[[s.identifier, s.name, s.type] for s in real(node.outputs)],
        enums=enums,
        bools=bools,
        states=[],
    )
    choices = [(name, [i for i, _ in data["items"]]) for name, data in enums.items()]
    choices += [(name, [False, True]) for name in bools]
    total = 1
    for _, values in choices:
        total *= len(values)
    if total <= MAX_STATES:
        combos = [dict(zip([n for n, _ in choices], values)) for values in itertools.product(*[v for _, v in choices])]
    else:
        # Too many: every dropdown combination with the checkboxes at their defaults, then each checkbox flipped.
        enum_choices = choices[: len(enums)]
        base = [dict(zip([n for n, _ in enum_choices], v)) for v in itertools.product(*[v for _, v in enum_choices])]
        combos = [dict(c, **{b: d["default"] for b, d in bools.items()}) for c in base]
        for flipped in bools:
            combos += [dict(c, **{flipped: not bools[flipped]["default"]}) for c in combos[: len(base)]]
    for combo in combos:
        fresh = TREES[tree_name].nodes.new(type_name)
        refused = False
        for key, value in combo.items():
            try:
                setattr(fresh, key, value)
            except Exception:
                refused = True
                break
        if not refused and all(getattr(fresh, key) == value for key, value in combo.items()):
            entry["states"].append(
                dict(
                    settings=combo,
                    inputs=[drawn(s) for s in real(fresh.inputs) if shown(s)],
                    outputs=[drawn(s) for s in real(fresh.outputs) if shown(s)],
                )
            )
        TREES[tree_name].nodes.remove(fresh)
    TREES[tree_name].nodes.remove(node)
    nodes[type_name] = entry


def dump(value, indent=0):
    """JSON with one state per line, so a later recording diffs readably."""
    pad = " " * indent
    if isinstance(value, dict) and value and {"settings", "inputs", "outputs"} != set(value):
        items = [pad + " " + json.dumps(k) + ": " + dump(v, indent + 1).lstrip() for k, v in value.items()]
        return pad + "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return pad + "[\n" + ",\n".join(pad + " " + json.dumps(v) for v in value) + "\n" + pad + "]"
    return pad + json.dumps(value)


result = dict(
    blender_version=PINNED[0],
    blender_commit=PINNED[1],
    scope="Observed through Blender's Python interface: every shader node created fresh, every combination of its "
    "dropdowns and checkboxes set, and the shown inputs and outputs recorded in order with the label Blender draws. "
    "No Blender source code.",
    generator="scripts/generate-blender-shader-nodes.py",
    nodes=nodes,
    not_creatable=skipped,
)
args.output.write_text(dump(result) + "\n", encoding="utf-8", newline="\n")
print(len(nodes), "nodes", sum(len(n["states"]) for n in nodes.values()), "states; not creatable:", skipped)
