# SPDX-License-Identifier: Apache-2.0
"""Tab-menu entries that place a Cycles shader node with one dropdown option already chosen.

Typing "max" in the Tab menu offers "Maximum (Math)": the ordinary Math node with Operation set
to maximum. Each entry is a Houdini shelf tool bound to the plain node's own Tab-menu operator
type, so it is offered exactly where the plain node is, and nowhere else. The entries live in a
submenu "<Node>: <Dropdown>" beside the plain node, so the category lists stay as they are.

The tools are generated from the registered node types when a build stages its host
(scripts/generate-tab-options.py writes host/toolbar/CyclesNodeOptions.shelf). Option tokens,
labels, node labels, icons and Tab submenus all come from the live definitions; OPTION_MENUS is
the only curated input.
"""

import re
from xml.sax.saxutils import escape, quoteattr

# Which dropdown of which node gets one Tab entry per option.
#
# Rule: the dropdown that changes what the node computes (its operation, type, mode, feature or
# component). Secondary settings get no entries: dimensions, distance metric, interpolation,
# colour space or data type, extension, projection, coordinate space, microfacet distribution,
# phase function, subsurface method, direction and profile. Where a node has two dropdowns of
# the first kind, the one an artist searches for is listed and the reason is given beside it.
# Hidden node types never get entries. Keys are engine node types (cycles::<type>::1); values
# are the dropdown's parameter name, or a row with the dropdown, the settings that go with every
# entry and the name the entries use for the node, where the dropdown only applies with such a
# setting (Blender offers those entries under that name as well).
OPTION_MENUS = {
    "math": "math_type",
    "vector_math": "math_type",
    "integer_math": "math_type",
    "boolean_math": "math_type",
    "clamp": "clamp_type",
    # Interpolation Type, not Data Type: "stepped" or "smooth step" are what artists type, while
    # Float or Vector follows from what the node is connected to.
    "map_range": "range_type",
    # Blending Mode, not Data Type: "multiply", "overlay" or "screen" are what artists type. The
    # blending modes apply to colours only, so these entries make Blender's Mix Color: the Mix
    # node with Data Type Color (a new Mix starts as Float).
    "mix_color": dict(parameter="blend_type", settings=dict(data_type="color"), node="Mix Color"),
    "noise_texture": "type",
    # Feature, not Distance Metric: F1, F2, Smooth F1 and Distance to Edge are separate looks.
    "voronoi_texture": "feature",
    "wave_texture": "wave_type",
    "gradient_texture": "gradient_type",
    "vector_rotate": "rotate_type",
    "vector_transform": "transform_type",
    "mapping": "mapping_type",
    "combine_color": "color_type",
    "separate_color": "color_type",
    "toon_bsdf": "component",
    "hair_bsdf": "component",
    # Model, not Parametrization: the model is the scattering function itself.
    "principled_hair_bsdf": "model",
    "sky_texture": "sky_type",
}

SHELF_FILE = "toolbar/CyclesNodeOptions.shelf"
CATEGORY = "Vop"
# A dropdown's section break (Blender's menus have them); not an option.
SEPARATOR = "_separator_"


def rows(menus=None):
    """The table as rows: kind -> dict(parameter, settings, node)."""
    menus = OPTION_MENUS if menus is None else menus
    return {
        kind: dict(parameter=row, settings={}, node=None)
        if isinstance(row, str)
        else dict(parameter=row["parameter"], settings=dict(row.get("settings", {})), node=row.get("node"))
        for kind, row in menus.items()
    }


def options(dropdown):
    """(token, label) of the dropdown's options, without its section breaks."""
    return [(token, label) for token, label in zip(dropdown["items"], dropdown["labels"]) if token != SEPARATOR]


def operator_name(kind):
    return f"cycles::{kind}::1"


def node_label(description):
    """The plain entry reads "Cycles Math"; inside the Cycles submenus "Math" is enough."""
    return description[len("Cycles ") :] if description.startswith("Cycles ") else description


def _word(word):
    if not word.islower():
        return word  # authored case such as fBM, 2D or Henyey-Greenstein stays as written
    letters = word.replace("-", "")
    if letters.isalpha() and len(letters) <= 3 and not set(letters) & set("aeiou"):
        return word.upper()  # rgb, hsv, gcd, xyz
    return word[0].upper() + word[1:]


def option_label(token, label):
    """Entry text for one dropdown option, taken from the dropdown's own label.

    A label that differs from its token was authored for people and is used as it is. A label
    that is still the engine token is presented mechanically: underscores become spaces and each
    lower-case word starts with a capital (words of up to three letters
    without a vowel are upper-case, as in RGB or XYZ).
    """
    if label != token:
        return label
    return " ".join(_word(word) for word in token.replace("_", " ").split())


def tool_name(kind, parameter, token):
    return "cycles_option_" + "__".join(re.sub(r"[^0-9A-Za-z_]", "_", part) for part in (kind, parameter, token))


def entries(node_types, menus=None):
    """Plan the entries from plain data describing the registered node types.

    node_types maps engine node type -> dict(label, hidden, icon, submenu, op_type, keywords,
    parameters) where parameters maps parameter name -> dict(label, items, labels). The plan
    fails when the table names a node or dropdown that does not exist, so it cannot go stale.
    """
    chosen = []
    for kind, row in rows(menus).items():
        parameter = row["parameter"]
        node = node_types.get(kind)
        if node is None:
            raise ValueError(f"Tab option table names a missing node type: {operator_name(kind)}")
        dropdown = node["parameters"].get(parameter)
        if dropdown is None or not options(dropdown):
            raise ValueError(f"Tab option table names a missing dropdown: {operator_name(kind)} {parameter}")
        for name, token in row["settings"].items():
            setting = node["parameters"].get(name)
            if setting is None or token not in setting["items"]:
                raise ValueError(f"Tab option table names a missing setting: {operator_name(kind)} {name}={token}")
        if not node["hidden"]:
            chosen.append((kind, row, node, dropdown))
    # Two nodes may share a name. Their entries then also name the Tab submenu that holds each
    # node, so every entry reads differently.
    counts = {}
    for _, row, node, _ in chosen:
        name = row["node"] or node_label(node["label"])
        counts[name] = counts.get(name, 0) + 1
    result = []
    for kind, row, node, dropdown in chosen:
        parameter = row["parameter"]
        name = row["node"] or node_label(node["label"])
        owner = name
        if counts[name] > 1:
            owner = f"{name}, {node['submenu'].rsplit('/', 1)[-1]}"
        submenu = f"{node['submenu']}/{name}: {dropdown['label']}"
        for token, label in options(dropdown):
            text = option_label(token, label)
            keywords = list(node["keywords"])
            if token.lower() not in text.lower():
                keywords.append(token)
            result.append(
                dict(
                    name=tool_name(kind, parameter, token),
                    label=f"{text} ({owner})",
                    node_type=operator_name(kind),
                    op_type=node["op_type"],
                    submenu=submenu,
                    icon=node["icon"],
                    keywords=keywords,
                    parameter=parameter,
                    token=token,
                    settings=dict(row["settings"]),
                    help=f"{node['label']} with {dropdown['label']} set to {text}"
                    + "".join(
                        f" and {node['parameters'][key]['label']} set to "
                        + dict(options(node["parameters"][key]))[value]
                        for key, value in row["settings"].items()
                    )
                    + ".",
                )
            )
    return result


def shelf_text(planned):
    """Serialize the planned entries as a Houdini shelf file (tools only, on no shelf)."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!-- SPDX-License-Identifier: Apache-2.0 -->",
        "<!-- Generated by scripts/generate-tab-options.py from the registered Cycles node types. -->",
        "<shelfDocument>",
    ]
    for entry in planned:
        call = "create_tool(kwargs, {!r}, {!r}, {!r}{})".format(
            entry["node_type"],
            entry["parameter"],
            entry["token"],
            ", " + repr(entry["settings"]) if entry.get("settings") else "",
        )
        lines += [
            f"  <tool name={quoteattr(entry['name'])} label={quoteattr(entry['label'])} icon={quoteattr(entry['icon'])}>",
            '    <toolMenuContext name="network">',
            f"      <contextOpType>{escape(entry['op_type'])}</contextOpType>",
            "    </toolMenuContext>",
            f"    <toolSubmenu>{escape(entry['submenu'])}</toolSubmenu>",
            f"    <helpText>{escape(entry['help'])}</helpText>",
            '    <script scriptType="python"><![CDATA[from cycles_houdini.materials.tab_options import create_tool',
            call + "]]></script>",
        ]
        if entry["keywords"]:
            lines.append("    <keywordList>")
            lines += [f"      <keyword>{escape(word)}</keyword>" for word in entry["keywords"]]
            lines.append("    </keywordList>")
        lines.append("  </tool>")
    lines.append("</shelfDocument>")
    return "\r\n".join(lines) + "\r\n"


def live_node_types():
    """Describe the registered Cycles VOP types and their plain Tab-menu tools (needs Houdini)."""
    import hou

    tools = hou.shelves.tools()
    result = {}
    for name, node_type in hou.vopNodeTypeCategory().nodeTypes().items():
        parts = name.split("::")
        if len(parts) != 3 or parts[0] != "cycles":
            continue
        tool = tools.get(hou.shelves.defaultToolName(CATEGORY, name))
        parameters = {}
        for template in node_type.parmTemplates():
            items = template.menuItems() if hasattr(template, "menuItems") else ()
            if items and template.type() in (hou.parmTemplateType.String, hou.parmTemplateType.Menu):
                parameters[template.name()] = dict(
                    label=template.label(), items=list(items), labels=list(template.menuLabels())
                )
        locations = tool.toolMenuLocations() if tool is not None else ()
        result[parts[1]] = dict(
            label=node_type.description(),
            hidden=node_type.hidden() or tool is None or not locations,
            icon=node_type.icon(),
            submenu=locations[0] if locations else "",
            op_type=tool.toolMenuOpType(hou.paneTabType.NetworkEditor) if tool is not None else "",
            keywords=list(tool.keywords()) if tool is not None else [],
            parameters=parameters,
        )
    return result


def create_tool(kwargs, node_type, parameter, token, settings=None):
    """Place the plain node exactly as its own Tab entry does, with one dropdown option set (and the
    settings of its table row).

    Houdini's generic tool applies kwargs["parms"] after creating, wiring and placing the node,
    so wire-drag connections and placement are the plain entry's. An option can hide the output a
    dragged wire went to (Vector Math's Dot Product shows only Value); the wire then comes from the
    first output the option shows, as Blender's search from a dragged link does.
    """
    import voptoolutils

    args = dict(kwargs)
    args["parms"] = dict(kwargs.get("parms") or {}, **(settings or {}), **{parameter: token})
    node = voptoolutils.genericTool(args, node_type)
    if node is not None:
        _keep_dragged_wires(node, kwargs.get("outputs") or ())
    return node


def _keep_dragged_wires(node, outputs):
    import hou

    dropped = False
    for target, index in outputs:
        if not isinstance(target, hou.Node):
            target = node.parent().node(str(target)) or hou.node(str(target))
        if target is not None and target.input(index) is None and node.outputNames():
            target.setInput(index, node, 0)
            dropped = True
    if dropped and node.userData("cycles_dormant_outputs") is not None:
        node.destroyUserData("cycles_dormant_outputs")  # the wire is back; nothing to restore later
