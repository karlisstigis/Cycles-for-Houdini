# SPDX-License-Identifier: Apache-2.0
"""Write the Blender input declarations of Principled BSDF and OpenPBR BSDF as a reference table.

    python scripts/blender-bsdf-declarations.py --blender <Blender Git checkout> --commit SHA
        [--output tests/fixtures/blender-bsdf-declarations.json]

Reads each node's declaration file at the given Blender commit (git show; the checkout's working
files are not used) and records, per input in declaration order: name, socket type, default, min,
max, subtype, panel, link-only (hide_value) and GPU-internal inputs. A node whose declaration file does not
exist at that commit (OpenPBR BSDF before Blender 5.4) is left out of the table. Panels are recorded with their
order and whether Blender shows them collapsed. Only these facts are copied, no Blender code.
tests/houdini_shader_blender_declarations_smoke.py compares the native Houdini nodes with the table.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODES = {
    "principled_bsdf": ("ShaderNodeBsdfPrincipled", "source/blender/nodes/shader/nodes/node_shader_bsdf_principled.cc"),
    "open_pbr_bsdf": ("ShaderNodeBsdfOpenPBR", "source/blender/nodes/shader/nodes/node_shader_bsdf_open_pbr.cc"),
    "glass_bsdf": ("ShaderNodeBsdfGlass", "source/blender/nodes/shader/nodes/node_shader_bsdf_glass.cc"),
    "metallic_bsdf": ("ShaderNodeBsdfMetallic", "source/blender/nodes/shader/nodes/node_shader_bsdf_metallic.cc"),
}


def uncommented(text):
    """The text with // and /* */ comments removed (string literals kept)."""
    result, i = [], 0
    while i < len(text):
        if text[i] == '"':
            end = text.index('"', i + 1)
            while text[end - 1] == "\\":
                end = text.index('"', end + 1)
            result.append(text[i : end + 1])
            i = end + 1
        elif text.startswith("//", i):
            i = text.index("\n", i)
        elif text.startswith("/*", i):
            i = text.index("*/", i) + 2
        else:
            result.append(text[i])
            i += 1
    return "".join(result)


def statements(body):
    """Split a comment-free function body into top-level statements (lambda bodies stay inside)."""
    result, depth, start, i = [], 0, 0, 0
    while i < len(body):
        c = body[i]
        if c == '"':
            i = body.index('"', i + 1)
            while body[i - 1] == "\\":
                i = body.index('"', i + 1)
        elif c in "({[":
            depth += 1
        elif c in ")}]":
            depth -= 1
        elif c == ";" and depth == 0:
            result.append(body[start:i])
            start = i + 1
        i += 1
    return result


def number(text):
    return float(text.strip().rstrip("f"))


def value(text):
    text = text.strip()
    if text in ("true", "false"):
        return text == "true"
    if text.startswith("{"):
        return [number(part) for part in text.strip("{}").split(",")]
    return number(text)


def call(statement, name):
    """Argument text of the first .name(...) call in a declaration chain, or None."""
    match = re.search(r"\." + name + r"\(", statement)
    if not match:
        return None
    depth, i = 1, match.end()
    while depth:
        depth += {"(": 1, ")": -1}.get(statement[i], 0)
        i += 1
    return statement[match.end() : i - 1]


def declarations(source):
    body = re.sub(r"(?m)^[ \t]*#.*$", "", uncommented(source))  # no preprocessor lines
    body = body[body.index("static void node_declare(") :]
    body = body[body.index("{") + 1 :]
    panels, builders, inputs = [], {"b": None}, []
    for statement in statements(body):
        statement = re.sub(r"\s+", " ", statement).strip()
        panel = re.match(r'PanelDeclarationBuilder &(\w+) = b\.add_panel\("([^"]+)"_ustr\)', statement)
        if panel:
            closed = call(statement, "default_closed")
            panels.append(dict(name=panel.group(2), default_closed=closed == "true"))
            builders[panel.group(1)] = panel.group(2)
            continue
        socket = re.match(r'(\w+)\.add_input<decl::(\w+)>\("([^"]+)"_ustr\)', statement)
        if not socket:
            continue
        owner, kind, name = socket.groups()
        entry = dict(name=name, id=name.lower().replace(" ", "_"), type=kind, panel=builders[owner])
        for key in ("default_value", "min", "max"):
            text = call(statement, key)
            if text is not None:
                entry["default" if key == "default_value" else key] = value(text)
        subtype = call(statement, "subtype")
        if subtype:
            entry["subtype"] = subtype
        entry["link_only"] = ".hide_value()" in statement
        entry["gpu_internal"] = call(statement, "available") == "is_gpu_internal"
        usage = call(statement, "usage_by_bool")
        if usage:
            match = re.match(r'"([^"]+)"_ustr, (true|false)', usage)
            entry["used_when"] = dict(input=match.group(1), value=match.group(2) == "true")
        if "default" not in entry and kind == "Bool":
            entry["default"] = False
        inputs.append(entry)
    return panels, inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--blender", type=Path, required=True, help="Blender Git checkout that contains the commit")
    parser.add_argument("--commit", required=True, help="Blender commit (5.3 line: 02f0899d, 5.4 trial: 6aed96fc)")
    parser.add_argument("--output", type=Path, default=ROOT / "tests/fixtures/blender-bsdf-declarations.json")
    args = parser.parse_args()
    commit = subprocess.run(
        ["git", "-C", str(args.blender), "rev-parse", "--verify", args.commit + "^{commit}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    table = dict(
        schema_version=1,
        generator="scripts/blender-bsdf-declarations.py",
        blender_commit=commit,
        scope="Input declarations (names, types, defaults, min/max, subtypes, panels) read from Blender's node "
        "declaration files. Facts only; no Blender code.",
        nodes={},
    )
    for kind, (idname, path) in NODES.items():
        shown = subprocess.run(["git", "-C", str(args.blender), "show", commit + ":" + path], capture_output=True)
        if shown.returncode:
            continue  # the node does not exist at this commit
        source = shown.stdout
        panels, inputs = declarations(source.decode("utf-8"))
        table["nodes"][kind] = dict(
            blender_idname=idname,
            source=path,
            source_sha256=hashlib.sha256(source).hexdigest(),
            panels=panels,
            inputs=inputs,
        )
    args.output.write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{args.output}: " + ", ".join(f"{k} {len(v['inputs'])} inputs" for k, v in table["nodes"].items()))


if __name__ == "__main__":
    main()
