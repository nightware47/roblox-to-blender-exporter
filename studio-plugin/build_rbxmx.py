"""Rebuild studio-plugin/RobloxBlenderExporter.rbxmx from RobloxBlenderExporter.lua."""

from __future__ import annotations

import os
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src_lua = os.path.join(here, "RobloxBlenderExporter.lua")
    dst_rbxmx = os.path.join(here, "RobloxBlenderExporter.rbxmx")

    with open(src_lua, "r", encoding="utf-8") as fh:
        code = fh.read().replace("\r\n", "\n")

    guid = "{" + str(uuid.uuid5(uuid.NAMESPACE_DNS, "velum.export-to-blender.plugin")).upper() + "}"
    rbxmx = (
        '<roblox xmlns:xmime="http://www.w3.org/2005/05/xmlmime" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:noNamespaceSchemaLocation="http://www.roblox.com/roblox.xsd" version="4">\n'
        "\t<External>null</External>\n"
        "\t<External>nil</External>\n"
        '\t<Item class="Script" referent="RBX01">\n'
        "\t\t<Properties>\n"
        '\t\t\t<BinaryString name="AttributesSerialize"></BinaryString>\n'
        '\t\t\t<SecurityCapabilities name="Capabilities">0</SecurityCapabilities>\n'
        '\t\t\t<bool name="DefinesCapabilities">false</bool>\n'
        '\t\t\t<bool name="Disabled">false</bool>\n'
        '\t\t\t<Content name="LinkedSource"><null></null></Content>\n'
        '\t\t\t<string name="Name">RobloxBlenderExporter</string>\n'
        '\t\t\t<token name="RunContext">0</token>\n'
        f'\t\t\t<string name="ScriptGuid">{guid}</string>\n'
        f'\t\t\t<ProtectedString name="Source">{escape(code)}</ProtectedString>\n'
        "\t\t</Properties>\n"
        "\t</Item>\n"
        "</roblox>\n"
    )

    with open(dst_rbxmx, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(rbxmx)

    parsed = next(
        e.text
        for e in ET.parse(dst_rbxmx).getroot().iter("ProtectedString")
        if e.attrib.get("name") == "Source"
    )
    assert parsed == code, "XML round-trip mismatch!"
    print(f"Built {dst_rbxmx} ({os.path.getsize(dst_rbxmx)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
