# SPDX-License-Identifier: Apache-2.0
"""Tab-menu option entries: the curated table, labels, the generated shelf and its build route."""

import ast
import importlib.util
import sys
from types import ModuleType
from unittest.mock import patch
from xml.etree import ElementTree as ET

import pytest

from support.paths import PACKAGE, ROOT

pytestmark = [pytest.mark.pure, pytest.mark.cpu]

spec = importlib.util.spec_from_file_location("cycles_tab_options", PACKAGE / "materials/tab_options.py")
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)


def node(label, submenu, parameters, hidden=False, kind="x"):
    return dict(
        label=label,
        hidden=hidden,
        icon="VOP_shader",
        submenu=submenu,
        op_type=f"cycles::Vop/{kind}::1",
        keywords=["cycles"],
        parameters={
            name: dict(label=text, items=[item for item, _ in options], labels=[shown for _, shown in options])
            for name, (text, options) in parameters.items()
        },
    )


def fixture():
    return dict(
        math=node(
            "Cycles Math",
            "Cycles/Converter",
            dict(math_type=("Operation", [("maximum", "maximum"), ("smooth_f1", "smooth_f1")])),
            kind="math",
        ),
        map_range=node("Cycles Map Range", "Cycles/Converter", dict(range_type=("Type", [("linear", "linear")]))),
        vector_map_range=node("Cycles Map Range", "Cycles/Vector", dict(range_type=("Type", [("linear", "linear")]))),
        sky_texture=node(
            "Cycles Sky Texture", "Cycles/Texture", dict(sky_type=("Type", [("preetham", "Preetham (Legacy)")]))
        ),
        secret=node("Cycles Secret", "Cycles/Converter", dict(mode=("Mode", [("a", "a")])), hidden=True),
        mix_color=node(
            "Cycles Mix",
            "Cycles/Color",
            dict(
                blend_type=(
                    "Blending Mode",
                    [("mix", "Mix"), ("_separator_", "_separator_"), ("multiply", "Multiply")],
                ),
                data_type=("Data Type", [("float", "Float"), ("color", "Color")]),
            ),
            kind="mix_color",
        ),
    )


MENUS = dict(
    math="math_type",
    map_range="range_type",
    vector_map_range="range_type",
    sky_texture="sky_type",
    secret="mode",
    mix_color=dict(parameter="blend_type", settings=dict(data_type="color"), node="Mix Color"),
)


def test_table_is_one_dropdown_per_node_with_a_stated_rule():
    source = (PACKAGE / "materials/tab_options.py").read_text(encoding="utf-8")
    assert "# Rule: the dropdown that changes what the node computes" in source
    rows = T.rows()
    assert rows and all(kind.isidentifier() and row["parameter"].isidentifier() for kind, row in rows.items())
    # Exactly one literal table: OPTION_MENUS is the only dict of node types in the module.
    tree = ast.parse(source)
    tables = [n for n in ast.walk(tree) if isinstance(n, ast.Dict) and len(n.keys) > 3]
    assert len(tables) == 1


@pytest.mark.parametrize(
    "token,label,expected",
    [
        ("maximum", "maximum", "Maximum"),
        ("smooth_f1", "smooth_f1", "Smooth F1"),
        ("euler_xyz", "euler_xyz", "Euler XYZ"),
        ("hsv", "hsv", "HSV"),
        ("gcd", "gcd", "GCD"),
        ("fBM", "fBM", "fBM"),
        ("Direct coloring", "Direct coloring", "Direct Coloring"),
        ("Henyey-Greenstein", "Henyey-Greenstein", "Henyey-Greenstein"),
        ("preetham", "Preetham (Legacy)", "Preetham (Legacy)"),
        ("multiply", "Multiply Colors", "Multiply Colors"),
    ],
)
def test_option_label_uses_the_dropdown_label_and_only_formats_raw_tokens(token, label, expected):
    assert T.option_label(token, label) == expected


def test_entries_follow_the_live_definitions():
    planned = T.entries(fixture(), MENUS)
    by_label = {entry["label"]: entry for entry in planned}
    assert set(by_label) == {
        "Maximum (Math)",
        "Smooth F1 (Math)",
        "Linear (Map Range, Converter)",
        "Linear (Map Range, Vector)",
        "Preetham (Legacy) (Sky Texture)",
        "Mix (Mix Color)",
        "Multiply (Mix Color)",
    }
    maximum = by_label["Maximum (Math)"]
    assert maximum["node_type"] == "cycles::math::1"
    assert maximum["op_type"] == "cycles::Vop/math::1"
    assert maximum["submenu"] == "Cycles/Converter/Math: Operation"
    assert (maximum["parameter"], maximum["token"]) == ("math_type", "maximum")
    assert maximum["keywords"] == ["cycles"]
    assert by_label["Smooth F1 (Math)"]["keywords"] == ["cycles", "smooth_f1"]
    assert by_label["Linear (Map Range, Vector)"]["submenu"] == "Cycles/Vector/Map Range: Type"
    assert not any(entry["node_type"] == "cycles::secret::1" for entry in planned), "hidden nodes get no entries"
    assert len({entry["name"] for entry in planned}) == len(planned)
    # Section breaks are not options; a row's settings go with each of its entries.
    assert not any(entry["token"] == T.SEPARATOR for entry in planned)
    multiply = by_label["Multiply (Mix Color)"]
    assert multiply["submenu"] == "Cycles/Color/Mix Color: Blending Mode"
    assert multiply["settings"] == dict(data_type="color") and maximum["settings"] == {}
    assert multiply["help"] == "Cycles Mix with Blending Mode set to Multiply and Data Type set to Color."


def test_table_naming_a_missing_node_or_dropdown_fails():
    with pytest.raises(ValueError, match="missing node type: cycles::gone::1"):
        T.entries(fixture(), dict(gone="type"))
    with pytest.raises(ValueError, match="missing dropdown: cycles::math::1 operation"):
        T.entries(fixture(), dict(math="operation"))
    with pytest.raises(ValueError, match="missing setting: cycles::mix_color::1 data_type=rotation"):
        T.entries(fixture(), dict(mix_color=dict(parameter="blend_type", settings=dict(data_type="rotation"))))


def test_shelf_binds_each_entry_to_the_plain_node_and_one_shared_function():
    planned = T.entries(fixture(), MENUS)
    text = T.shelf_text(planned)
    assert text == T.shelf_text(T.entries(fixture(), MENUS))
    assert text.count("\r\n") == text.count("\n")
    root = ET.fromstring(text.encode("utf-8"))
    assert root.find("toolshelf") is None, "entries are Tab-menu tools only, on no shelf"
    tools = root.findall("tool")
    assert [tool.get("label") for tool in tools] == [entry["label"] for entry in planned]
    for tool, entry in zip(tools, planned):
        assert tool.get("name") == entry["name"] and tool.get("icon") == "VOP_shader"
        assert tool.find("toolMenuContext").get("name") == "network"
        assert tool.find("toolMenuContext/contextOpType").text == entry["op_type"]
        assert tool.find("toolSubmenu").text == entry["submenu"]
        assert [k.text for k in tool.findall("keywordList/keyword")] == entry["keywords"]
        script = tool.find("script").text.splitlines()
        settings = f", {entry['settings']!r}" if entry["settings"] else ""
        assert script == [
            "from cycles_houdini.materials.tab_options import create_tool",
            f"create_tool(kwargs, {entry['node_type']!r}, {entry['parameter']!r}, {entry['token']!r}{settings})",
        ]


def test_create_tool_is_the_plain_generic_tool_with_the_option_as_a_parameter():
    calls = []
    module = ModuleType("voptoolutils")
    module.genericTool = lambda kwargs, node_type: calls.append((kwargs, node_type)) or "node"
    kwargs = dict(pane="pane", inputs=[("a", 0)], parms=dict(other=1))
    with patch.dict(sys.modules, {"voptoolutils": module}):
        assert T.create_tool(kwargs, "cycles::math::1", "math_type", "maximum") == "node"
    assert calls == [
        (dict(pane="pane", inputs=[("a", 0)], parms=dict(other=1, math_type="maximum")), "cycles::math::1")
    ]
    assert kwargs["parms"] == dict(other=1), "the caller's kwargs are not changed"
    with patch.dict(sys.modules, {"voptoolutils": module}):
        T.create_tool({}, "cycles::mix_color::1", "blend_type", "multiply", dict(data_type="color"))
    assert calls[-1] == (dict(parms=dict(data_type="color", blend_type="multiply")), "cycles::mix_color::1")


def test_the_build_generates_seals_and_ships_the_entries():
    stage = (ROOT / "scripts/stage-development.ps1").read_text(encoding="utf-8")
    call = "Invoke-StagingHython 'generate-tab-options' @((Join-Path $taskRoot 'scripts/generate-tab-options.py'),$hostRoot)"
    # Generated with the other node-type-derived files: inside the authoring package, before sealing.
    assert (
        stage.index("$env:HOUDINI_PACKAGE_DIR=$authoringPackages") < stage.index(call) < stage.index("$assetTool seal")
    )
    recipe = (ROOT / "scripts/runtime-assets.py").read_text(encoding="utf-8")
    assert '"scripts/generate-tab-options.py",' in recipe
    spec = importlib.util.spec_from_file_location("release_package_tab_options", ROOT / "scripts/release-package.py")
    package = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(package)
    assert T.SHELF_FILE in package.GENERATED_RUNTIME
    generator = (ROOT / "scripts/generate-tab-options.py").read_text(encoding="utf-8")
    assert "tab_options.entries(tab_options.live_node_types())" in generator
    assert not (ROOT / "houdini" / T.SHELF_FILE).exists(), "the entries are generated, not committed"
