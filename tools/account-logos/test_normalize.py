"""Tests for tools/account-logos/normalize.py allowlists (#187)."""
from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import normalize


def svg(body: str = "", root_attrs: str = "") -> bytes:
    extra = f" {root_attrs}" if root_attrs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"{extra}>{body}</svg>'.encode("utf-8")


class NormalizeAllowlistTests(unittest.TestCase):
    def test_allowed_mark_passes_and_wraps(self) -> None:
        dropped: list[str] = []
        out = normalize.normalize_svg(svg('<rect x="1" y="1" width="8" height="8" fill="#000"/>'), dropped)
        self.assertEqual(dropped, [])
        wrapper = ET.fromstring(out)
        self.assertEqual(wrapper.tag, f"{{{normalize.SVG_NS}}}svg")
        self.assertEqual(wrapper.get("viewBox"), "0 0 11.6 11.6")
        self.assertEqual(len(wrapper), 1)
        inner = wrapper[0]
        self.assertEqual(inner.tag, f"{{{normalize.SVG_NS}}}svg")
        self.assertEqual(inner.get("x"), "0.8")
        self.assertEqual(inner.get("y"), "0.8")
        self.assertEqual(inner.get("width"), "10")
        self.assertEqual(inner.get("height"), "10")

    def test_disallowed_and_forbidden_elements_rejected(self) -> None:
        cases = [
            ("<text>x</text>", "allowed_elements"),
            ('<pattern id="p"/>', "allowed_elements"),
            ('<a href="#x"/>', "allowed_elements"),
            ('<filter id="f"><feImage/></filter>', "allowed_elements"),
            ("<script/>", "forbidden element"),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                with self.assertRaises(normalize.Rejected) as ctx:
                    normalize.normalize_svg(svg(body))
                self.assertIn(expected, str(ctx.exception))

    def test_disallowed_attributes_dropped_and_noted(self) -> None:
        cases = [
            ("data-name", '<rect data-name="x"/>'),
            ("font-family", '<rect font-family="Arial"/>'),
            ("role", '<rect role="img"/>'),
            ("enable-background", '<g enable-background="new"/>'),
        ]
        for attr, body in cases:
            with self.subTest(attr=attr):
                dropped: list[str] = []
                out = normalize.normalize_svg(svg(body), dropped)
                el = ET.fromstring(out)[0][0]
                self.assertNotIn(attr, el.attrib)
                self.assertEqual(len(dropped), 1)
                self.assertIn(attr, dropped[0])

    def test_style_declarations_cleaned_or_kept(self) -> None:
        dropped: list[str] = []
        out = normalize.normalize_svg(svg('<rect style="fill:#fff;font-family:Arial;--x:1"/>'), dropped)
        rect = ET.fromstring(out)[0][0]
        self.assertEqual(rect.get("style"), "fill:#fff")
        self.assertEqual(len(dropped), 2)

        dropped_all: list[str] = []
        out_all = normalize.normalize_svg(svg('<rect style="font-family:Arial"/>'), dropped_all)
        rect_all = ET.fromstring(out_all)[0][0]
        self.assertNotIn("style", rect_all.attrib)
        self.assertEqual(len(dropped_all), 1)

        dropped_none: list[str] = []
        raw_style = "fill:#fff; stroke-width:2;"
        out_none = normalize.normalize_svg(svg(f'<rect style="{raw_style}"/>'), dropped_none)
        rect_none = ET.fromstring(out_none)[0][0]
        self.assertEqual(rect_none.get("style"), raw_style)
        self.assertEqual(dropped_none, [])

    def test_only_css_whitespace_is_trimmed_and_a_property_is_ascii(self) -> None:
        """Review of #187: the gate and the normaliser read a property the same way. U+FEFF, a no-break space or an
        em space before `fill` is part of the name (CSS does not skip them), and a Kelvin sign is not a `k`."""
        for raw in ("\ufefffill:#fff", "\u00a0fill:#fff", "\u2003fill:#fff", "stro\u212ae:#fff"):
            with self.subTest(style=raw):
                dropped: list[str] = []
                out = normalize.normalize_svg(svg(f'<rect style="{raw}"/>'), dropped)
                self.assertNotIn("style", ET.fromstring(out)[0][0].attrib)
                self.assertEqual(len(dropped), 1)
        dropped = []
        raw = " FILL : #fff ;\tStroke:none"
        out = normalize.normalize_svg(svg(f'<rect style="{raw}"/>'), dropped)
        self.assertEqual((ET.fromstring(out)[0][0].get("style"), dropped), (raw.replace("\t", " "), []))

    def test_character_references_are_checked_after_parsing(self) -> None:
        """Review of #187: `&#117;rl(` is not `url(` in the raw text; only the check of the serialised output
        (`check_text(result)`) sees it."""
        cases = [
            ('<rect fill="&#117;rl(https://example.invalid/x.svg#g)"/>', "forbidden pattern"),
            ('<rect style="fill:&#117;rl(https://example.invalid/x.svg#g)"/>', "forbidden pattern"),
            ('<rect style="fill:url(&#100;ata:image/png;base64,AA)"/>', "forbidden"),
            ("<title>&#117;rl(//example.invalid/x)</title>", "forbidden pattern"),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                with self.assertRaises(normalize.Rejected) as ctx:
                    normalize.normalize_svg(svg(body))
                self.assertIn(expected, str(ctx.exception))

    def test_editor_namespace_attribute_dropped_silently(self) -> None:
        dropped: list[str] = []
        out = normalize.normalize_svg(
            svg('<g inkscape:label="x"/>', 'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'),
            dropped,
        )
        g = ET.fromstring(out)[0][0]
        self.assertEqual(g.attrib, {})
        self.assertEqual(dropped, [])

    def test_xlink_xml_space_survive_and_external_href_rejected(self) -> None:
        dropped: list[str] = []
        out = normalize.normalize_svg(
            svg('<use xlink:href="#a"/>', 'xmlns:xlink="http://www.w3.org/1999/xlink" xml:space="preserve"'),
            dropped,
        )
        self.assertEqual(dropped, [])
        inner = ET.fromstring(out)[0]
        self.assertEqual(inner.get(f"{{{normalize.XML_NS}}}space"), "preserve")
        self.assertEqual(inner[0].get(f"{{{normalize.XLINK_NS}}}href"), "#a")

        with self.assertRaises(normalize.Rejected) as ctx:
            normalize.normalize_svg(svg('<use href="https://example.invalid/x.svg#a"/>'))
        self.assertIn("non-fragment href", str(ctx.exception))

    def test_event_handler_attribute_rejected(self) -> None:
        with self.assertRaises(normalize.Rejected) as ctx:
            normalize.normalize_svg(svg('<rect onclick="x()"/>'))
        self.assertIn("event-handler", str(ctx.exception))

    def test_bundled_logos_stay_inside_allowlists(self) -> None:
        logos_dir = Path(__file__).resolve().parents[2] / "frontend/src/assets/logos"
        svg_files = sorted(logos_dir.glob("*.svg"))
        self.assertGreaterEqual(len(svg_files), 10)
        allowed_elements = set(normalize.RULES["allowed_elements"])
        allowed_attributes = set(normalize.RULES["allowed_attributes"])
        allowed_style = set(normalize.RULES["allowed_style_properties"])

        for path in svg_files:
            root = ET.fromstring(path.read_bytes())
            for el in root.iter():
                _, local = normalize.split(el.tag)
                self.assertIn(local, allowed_elements, f"{path.name}: <{local}>")
                for attr_name, attr_val in el.attrib.items():
                    rname = normalize.rule_name(*normalize.split(attr_name))
                    self.assertIn(rname, allowed_attributes, f"{path.name}: <{local} {attr_name}>")
                    if rname == "style":
                        for decl in attr_val.split(";"):
                            if not decl.strip():
                                continue
                            prop, colon, _ = decl.partition(":")
                            self.assertEqual(colon, ":", f"{path.name}: malformed style {decl!r}")
                            self.assertIn(
                                prop.strip().lower(),
                                allowed_style,
                                f"{path.name}: style property {prop!r}",
                            )

    def test_rules_lists_have_no_duplicates_and_no_overlap(self) -> None:
        for key in ("allowed_elements", "allowed_attributes", "allowed_style_properties"):
            values = normalize.RULES[key]
            self.assertEqual(len(values), len(set(values)), f"duplicate entries in {key}")
        overlap = set(normalize.RULES["allowed_elements"]) & set(normalize.RULES["forbidden_elements"])
        self.assertEqual(overlap, set())


if __name__ == "__main__":
    unittest.main()
