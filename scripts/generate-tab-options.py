# SPDX-License-Identifier: Apache-2.0
"""Generate the Tab-menu entries that place a Cycles node with one dropdown option chosen.

Run under the staged host's hython/package environment:
    hython scripts/generate-tab-options.py HOST

Writes HOST/toolbar/CyclesNodeOptions.shelf once, from the registered node types and their
plain Tab-menu tools (cycles_houdini.materials.tab_options). Fails when the curated table names a
node or dropdown that the build does not register.
"""

from pathlib import Path
import sys

from cycles_houdini.materials import tab_options


def generate(host):
    planned = tab_options.entries(tab_options.live_node_types())
    target = host / tab_options.SHELF_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8", newline="") as stream:
        stream.write(tab_options.shelf_text(planned))
    return planned


if __name__ == "__main__":
    print(f"Wrote {len(generate(Path(sys.argv[1])))} Tab-menu option entries")
