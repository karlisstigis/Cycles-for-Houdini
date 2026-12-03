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
# are the dropdown's parameter name.
OPTION_MENUS = {
    "math": "math_type",
    "vector_math": "math_type",
    "integer_math": "math_type",
    "boolean_math": "math_type",
    "clamp": "clamp_type",
    "map_range": "range_type",
    "vector_map_range": "range_type",
    # Blend Mode, not Data Type: "multiply", "overlay" or "screen" are what artists type.
    "mix_color": "blend_type",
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
    menus = OPTION_MENUS if menus is None else menus
    chosen = []
    for kind, parameter in menus.items():
        node = node_types.get(kind)
        if node is None:
            raise ValueError(f"Tab option table names a missing node type: {operator_name(kind)}")
        dropdown = node["parameters"].get(parameter)
        if dropdown is None or not dropdown["items"]:
            raise ValueError(f"Tab option table names a missing dropdown: {operator_name(kind)} {parameter}")
        if not node["hidden"]:
            chosen.append((kind, parameter, node, dropdown))
    # Two nodes may share a label (Map Range for floats and for vectors). Their entries then
    # also name the Tab submenu that holds each node, so every entry reads differently.
    counts = {}
    for _, _, node, _ in chosen:
        counts[node_label(node["label"])] = counts.get(node_label(node["label"]), 0) + 1
    result = []
    for kind, parameter, node, dropdown in chosen:
        name = node_label(node["label"])
        owner = name
        if counts[name] > 1:
            owner = f"{name}, {node['submenu'].rsplit('/', 1)[-1]}"
        submenu = f"{node['submenu']}/{name}: {dropdown['label']}"
        for token, label in zip(dropdown["items"], dropdown["labels"]):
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
                    help=f"{node['label']} with {dropdown['label']} set to {text}.",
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
        call = "create_tool(kwargs, {!r}, {!r}, {!r})".format(entry["node_type"], entry["parameter"], entry["token"])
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


def create_tool(kwargs, node_type, parameter, token):
    """Place the plain node exactly as its own Tab entry does, with one dropdown option set.

    Houdini's generic tool applies kwargs["parms"] after creating, wiring and placing the node,
    so wire-drag connections and placement are the plain entry's.
    """
    import voptoolutils

    args = dict(kwargs)
    args["parms"] = dict(kwargs.get("parms") or {}, **{parameter: token})
    return voptoolutils.genericTool(args, node_type)
