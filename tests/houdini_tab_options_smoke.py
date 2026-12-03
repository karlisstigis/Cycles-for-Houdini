# SPDX-License-Identifier: Apache-2.0
"""Tab-menu option entries: in sync with the registered nodes, bound to the plain node, and placing it."""

from support.paths import artifacts_root
import json
import os
from pathlib import Path

import hou
import toolutils
from cycles_houdini.materials import tab_options

destination = artifacts_root() / "stage3/materials/tab-options"
destination.mkdir(parents=True, exist_ok=True)
report = dict(checks=[])
host = Path(os.environ["CYCLES_HOUDINI_HOST_ROOT"])
shelf = host / tab_options.SHELF_FILE

# The staged file is exactly what the registered node types produce now.
live = tab_options.live_node_types()
planned = tab_options.entries(live)
with shelf.open(encoding="utf-8", newline="") as stream:
    assert stream.read() == tab_options.shelf_text(planned), "Staged Tab option entries differ from the live node types"
report["checks"].append("The staged shelf equals the entries generated from the registered node types")

# Every option of every chosen dropdown has exactly one entry, and nothing else has one.
expected = set()
for kind, row in tab_options.rows().items():
    parameter = row["parameter"]
    node = live[kind]
    assert parameter in node["parameters"], (kind, parameter)
    assert not node["hidden"], kind
    expected.update(
        (tab_options.operator_name(kind), parameter, token)
        for token, _ in tab_options.options(node["parameters"][parameter])
    )
actual = [(entry["node_type"], entry["parameter"], entry["token"]) for entry in planned]
assert len(actual) == len(set(actual)) and set(actual) == expected
labels = [entry["label"] for entry in planned]
assert len(labels) == len(set(labels)), "Two Tab option entries read the same"
assert len({entry["name"] for entry in planned}) == len(planned)
report["entries"] = len(planned)
report["labels"] = labels
report["checks"].append("The table names only registered nodes and dropdowns; one entry per option; unique labels")

# Each entry is a loaded tool bound to the same Tab-menu operator type as the plain node.
tools = hou.shelves.tools()
pane_type = hou.paneTabType.NetworkEditor
for entry in planned:
    tool = tools.get(entry["name"])
    assert tool is not None, entry["name"]
    plain = tools[hou.shelves.defaultToolName(tab_options.CATEGORY, entry["node_type"])]
    assert Path(tool.filePath()).resolve() == shelf.resolve()
    assert tool.label() == entry["label"]
    assert tool.toolMenuOpType(pane_type) == plain.toolMenuOpType(pane_type) == entry["op_type"]
    assert tool.toolMenuCategories(pane_type) == plain.toolMenuCategories(pane_type)
    assert tool.toolMenuLocations() == (entry["submenu"],)
    assert entry["submenu"].startswith(plain.toolMenuLocations()[0] + "/")
    assert tool.icon() == plain.icon()
report["checks"].append(
    "Every entry is a loaded tool with the plain node's Tab operator type and categories, in a submenu of its location"
)


class Pane(hou.PathBasedPaneTab):
    """The parts of a network editor that the generic tool uses outside a Network Editor pane."""

    def __init__(self, network):
        self.network = network
        self.current = None

    def pwd(self):
        return self.network

    def currentNode(self):
        return self.network

    def setCurrentNode(self, node, pick_node=True):
        self.current = node


toolutils.homeToSelectionNetworkEditorsFor = lambda node: None  # needs a desktop
builder = hou.node("/mat").createNode("cycles::material::1", "tab_options", run_init_scripts=False)
source = builder.createNode("cycles::value::1", "source")
target = builder.createNode("cycles::surface_output::1", "target")
pane = Pane(builder)


def run(tool, wire):
    before = set(builder.children())
    exec(tool.script(), dict(kwargs=dict(wire, pane=pane)))
    [node] = set(builder.children()) - before
    assert pane.current == node
    links = [(c.inputIndex(), c.inputNode().name(), c.outputIndex()) for c in node.inputConnections()]
    links += [(c.outputIndex(), c.outputNode().name(), c.inputIndex()) for c in node.outputConnections()]
    return node, links


wires = dict(none={}, from_output=dict(inputs=[(source.name(), 0)]), to_input=dict(outputs=[(target.name(), 0)]))
connected = 0
for entry in planned:
    tool = tools[entry["name"]]
    plain = tools[hou.shelves.defaultToolName(tab_options.CATEGORY, entry["node_type"])]
    for wire_name, wire in wires.items():
        node, links = run(tool, wire)
        assert node.type().name() == entry["node_type"]
        assert node.parm(entry["parameter"]).evalAsString() == entry["token"], (entry["name"], wire_name)
        for name, value in entry["settings"].items():
            assert node.parm(name).evalAsString() == value, (entry["name"], name)
        node.destroy()  # before the reference, which would otherwise be inserted after it
        reference, reference_links = run(plain, wire)
        assert links == reference_links, (entry["name"], wire_name, links, reference_links)
        connected += bool(links)
        reference.destroy()
report["placements"] = len(planned) * len(wires)
report["placements_with_wires"] = connected
report["checks"].append(
    "Each entry's own tool script places the plain node type with the option set, wired like the plain entry"
    " for no wire, a wire from an output and a wire into an input"
)
report["untested"] = "Tab menu display, search ranking and submenu appearance need a desktop session"
report["result"] = "passed"
(destination / "houdini-tab-options-smoke.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(dict(result="passed", entries=len(planned), placements=report["placements"], wired=connected)))
