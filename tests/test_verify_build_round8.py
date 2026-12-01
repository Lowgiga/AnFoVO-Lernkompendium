"""Round 8 regressions for the CodeRabbit findings on the Impressum verifier.

The CodeRabbit review of PR #17 listed 28 findings on the static build
verification. Every finding gets a positive and a negative regression here:

* the positive case keeps the contact link visible, and
* the negative case hides it.

The expectations of the HTML fixtures were measured in Chromium: every
fixture was rendered in a browser and the visible result was recorded
before the fixture became a regression. The Markdown fixtures follow the
CommonMark rules for the link tokens and the HTML5 rules for the parsing.

The verifier is loaded as a module, so a regression runs without a
subprocess and without a temporary copy of the project.
"""

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "tests" / "verify-build.py"
EMAIL = "Vid80gmx@gmail.com"
LINK = f'<a href="mailto:{EMAIL}">{EMAIL}</a>'
MARKDOWN_LINK = f"[{EMAIL}](mailto:{EMAIL})"


def load_verifier():
    """Load the verifier as a module without running its report.

    The script body of the verifier parses the command line while the
    module is loaded. The arguments are replaced with a help request, so
    the load stops after the argument parsing: every function is defined,
    but no report is written.
    """
    spec = importlib.util.spec_from_file_location("verify_build_round8", VERIFIER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    argv = sys.argv
    sys.argv = [str(VERIFIER), "--help"]
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            spec.loader.exec_module(module)
    except SystemExit:
        pass
    finally:
        sys.argv = argv
    return module


VERIFIER_MODULE = load_verifier()


class Round8CodeRabbitRegressions(unittest.TestCase):
    """The regressions for the 28 findings of the Round 8 review."""

    def assert_html_visible(self, fragment, expected):
        self.assertEqual(
            VERIFIER_MODULE.has_html_contact_link(fragment, EMAIL),
            expected,
            f"unexpected visibility for {fragment!r}",
        )

    def assert_markdown_visible(self, markdown, expected):
        self.assertEqual(
            VERIFIER_MODULE.has_markdown_contact_link(markdown, EMAIL),
            expected,
            f"unexpected visibility for {markdown!r}",
        )

    def styled(self, style):
        return f'<a style="{style}" href="mailto:{EMAIL}">{EMAIL}</a>'

    # Finding 3: the type of a calculation result survives until the
    # property validates it. A length is not an opacity.
    def test_round8_finding_03_calculation_keeps_its_type(self):
        # A length result is invalid for `opacity`, so the first
        # declaration stays in effect and the link stays visible.
        self.assert_html_visible(
            self.styled("opacity:1;opacity:calc(1px - 1px)"), True
        )
        # A number result of zero is a fully transparent opacity.
        self.assert_html_visible(
            self.styled("opacity:1;opacity:calc(1 - 1)"), False
        )
        self.assertEqual(
            VERIFIER_MODULE.css_calc_expression("1px - 1px"), (0.0, "px")
        )
        self.assertEqual(VERIFIER_MODULE.css_calc_expression("1 - 1"), (0.0, ""))

    # Finding 4: the operator spacing of the original token decides
    # whether the declaration is valid.
    def test_round8_finding_04_calculation_operator_spacing(self):
        # `calc(1-1)` has no whitespace around the operator, so the
        # browser drops the declaration and the link stays visible.
        self.assert_html_visible(
            self.styled("opacity:1;opacity:calc(1-1)"), True
        )
        # `calc(1 - 1)` is valid and makes the element transparent.
        self.assert_html_visible(
            self.styled("opacity:1;opacity:calc(1 - 1)"), False
        )
        self.assertTrue(VERIFIER_MODULE.css_calc_operators_are_spaced("1 - 1"))
        self.assertFalse(VERIFIER_MODULE.css_calc_operators_are_spaced("1-1"))

    # Finding 5: an alpha value outside the range is clamped, and only a
    # percentage is divided by 100.
    def test_round8_finding_05_alpha_is_clamped(self):
        self.assertEqual(VERIFIER_MODULE.css_alpha_number("2"), 1.0)
        self.assertEqual(VERIFIER_MODULE.css_alpha_number("2%"), 0.02)
        self.assertEqual(VERIFIER_MODULE.css_alpha_number("-1"), 0.0)
        self.assertEqual(VERIFIER_MODULE.css_alpha_number("0.5"), 0.5)
        # A single opaque layer leaves the link visible.
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(rgba(0,0,0,2),rgba(0,0,0,2))"
            ),
            True,
        )
        # Two identical opaque layers cancel each other out.
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(rgba(0,0,0,2),rgba(0,0,0,2)),"
                "linear-gradient(rgba(0,0,0,2),rgba(0,0,0,2));"
                "mask-composite:exclude"
            ),
            False,
        )

    # Finding 6: the last nibble of a four digit hex color carries the
    # alpha value.
    def test_round8_finding_06_hex_alpha_nibble(self):
        self.assertEqual(VERIFIER_MODULE.css_color_alpha("#000f"), 1.0)
        self.assertEqual(VERIFIER_MODULE.css_color_alpha("#0000"), 0.0)
        self.assertEqual(VERIFIER_MODULE.css_color_alpha("#000000ff"), 1.0)
        self.assert_html_visible(
            self.styled("mask-image:linear-gradient(#000f,#000f)"), True
        )
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(#000f,#000f),"
                "linear-gradient(#000f,#000f);mask-composite:exclude"
            ),
            False,
        )

    # Finding 7: `none` is a layer of its own in `mask-image`.
    def test_round8_finding_07_mask_none_layer(self):
        # A mask without any image does not mask the element.
        self.assert_html_visible(self.styled("mask-image:none"), True)
        # A transparent layer above an opaque one hides the element.
        self.assert_html_visible(
            self.styled(
                "mask-image:none,linear-gradient(transparent,transparent);"
                "mask-composite:intersect"
            ),
            False,
        )
        # A layer without an image is not composited at all.
        self.assert_html_visible(
            self.styled(
                "mask-image:none,linear-gradient(#000,#000);"
                "mask-composite:exclude"
            ),
            True,
        )

    # Finding 8: `initial` is a CSS-wide value and restores `add`.
    def test_round8_finding_08_mask_composite_initial(self):
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(#000,#000),"
                "linear-gradient(#000,#000);mask-composite:exclude;"
                "mask-composite:initial"
            ),
            True,
        )
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(#000,#000),"
                "linear-gradient(#000,#000);mask-composite:exclude"
            ),
            False,
        )

    # Finding 9: the `mask` shorthand carries the image and the operator
    # of every layer.
    def test_round8_finding_09_mask_shorthand(self):
        self.assert_html_visible(
            self.styled("mask:linear-gradient(#000,#000) no-repeat"), True
        )
        self.assert_html_visible(
            self.styled("mask:linear-gradient(transparent,transparent) no-repeat"),
            False,
        )

    # Finding 10: an empty item in a list invalidates the declaration.
    def test_round8_finding_10_empty_list_items_are_rejected(self):
        self.assertEqual(
            VERIFIER_MODULE.split_css_top_level("a,b,", keep_empty=True),
            ["a", "b", ""],
        )
        self.assertFalse(
            VERIFIER_MODULE.css_mask_is_valid("linear-gradient(#000,#000),")
        )
        # The second declaration has a trailing comma, so the browser
        # keeps the first one and the link stays hidden.
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(transparent,transparent);"
                "mask-image:linear-gradient(black,black),"
            ),
            False,
        )
        self.assert_html_visible(
            self.styled("mask-image:linear-gradient(#000,#000)"), True
        )

    # Finding 11: a polygon vertex is a pair of coordinates, not a list
    # of single coordinates.
    def test_round8_finding_11_polygon_coordinate_pairs(self):
        # The browser ignores the invalid declaration and the link stays
        # visible.
        self.assert_html_visible(
            self.styled("clip-path:polygon(0px, 0px, 0px, 0px, 0px, 0px)"),
            True,
        )
        # The valid polygon with three coincident vertices clips the
        # element away.
        self.assert_html_visible(
            self.styled("clip-path:polygon(0px 0px, 0px 0px, 0px 0px)"), False
        )
        self.assertFalse(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(0px, 0px, 0px, 0px, 0px, 0px)"
            )
        )
        self.assertTrue(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(0px 0px, 0px 0px, 0px 0px)"
            )
        )

    # Finding 12: a signed area of zero does not prove an empty fill.
    def test_round8_finding_12_polygon_signed_area(self):
        # The two lobes of the bow tie cancel each other out, but the
        # polygon still has a filled area.
        self.assert_html_visible(
            self.styled(
                "clip-path:polygon(evenodd, 0% 0%, 100% 100%, 0% 100%, 100% 0%)"
            ),
            True,
        )
        self.assert_html_visible(
            self.styled("clip-path:polygon(0px 0px, 0px 0px, 0px 0px)"), False
        )

    # Finding 13: the arguments of a shape function are read to the
    # matching closing parenthesis.
    def test_round8_finding_13_circle_arguments_are_balanced(self):
        self.assert_html_visible(
            self.styled("clip-path:circle(calc(1px - 1px))"), False
        )
        self.assert_html_visible(self.styled("clip-path:circle(20px)"), True)

    # Finding 14: the radii of an ellipse are separate from its center.
    def test_round8_finding_14_ellipse_radii(self):
        self.assert_html_visible(
            self.styled("clip-path:ellipse(0px 20px at center)"), False
        )
        self.assert_html_visible(
            self.styled("clip-path:ellipse(20px 20px at center)"), True
        )

    # Finding 15: a known zero wins over an unknown layer.
    def test_round8_finding_15_known_zero_intersection(self):
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(transparent,transparent),"
                "linear-gradient(black,transparent);mask-composite:intersect"
            ),
            False,
        )
        self.assert_html_visible(
            self.styled("mask-image:linear-gradient(#000,#000)"), True
        )

    # Finding 16: the geometry of a layer decides where it covers the
    # element.
    def test_round8_finding_16_mask_layer_geometry(self):
        # The two bands cover the element without overlapping.
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(#000,#000),"
                "linear-gradient(#000,#000);mask-size:100% 24px,100% 24px;"
                "mask-position:0 0,0 24px;mask-repeat:no-repeat;"
                "mask-composite:exclude"
            ),
            True,
        )
        # The coincident bands cancel each other out.
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(#000,#000),"
                "linear-gradient(#000,#000);mask-size:100% 24px,100% 24px;"
                "mask-position:0 0,0 0;mask-repeat:no-repeat;"
                "mask-composite:exclude"
            ),
            False,
        )

    # Finding 17: a short operator list repeats instead of padding the
    # missing operators with `add`.
    def test_round8_finding_17_mask_composite_repeats_the_list(self):
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(transparent,transparent),"
                "linear-gradient(#000,#000),linear-gradient(#000,#000);"
                "mask-composite:exclude"
            ),
            False,
        )
        self.assert_html_visible(
            self.styled(
                "mask-image:linear-gradient(transparent,transparent),"
                "linear-gradient(#000,#000),linear-gradient(#000,#000);"
                "mask-composite:add"
            ),
            True,
        )

    # Finding 18: the mask check reuses the effective declarations.
    def test_round8_finding_18_mask_uses_the_effective_declarations(self):
        hidden = (
            "mask-image:linear-gradient(#000,#000),"
            "linear-gradient(#000,#000);mask-composite:exclude"
        )
        visible = "mask-image:linear-gradient(#000,#000)"
        self.assertTrue(
            VERIFIER_MODULE.style_mask_fully_clips(
                VERIFIER_MODULE.effective_inline_style(hidden)
            )
        )
        self.assertTrue(VERIFIER_MODULE.style_suppresses_paint(hidden))
        self.assertFalse(
            VERIFIER_MODULE.style_mask_fully_clips(
                VERIFIER_MODULE.effective_inline_style(visible)
            )
        )
        self.assertFalse(VERIFIER_MODULE.style_suppresses_paint(visible))

    # Finding 19: the search for the next definition item stops at a
    # nested list.
    def test_round8_finding_19_definition_item_stops_at_a_nested_list(self):
        self.assert_html_visible(
            "<dl><dt>Outer</dt><dd hidden><dl><dt>Inner</dt><dd>"
            + LINK
            + "</dd></dl></dd></dl>",
            False,
        )
        # The visible sibling of a definition item keeps the link visible.
        self.assert_html_visible("<dl><dt>One<dt>" + LINK + "</dt></dl>", True)

    # Finding 20: an open paragraph is closed before a definition item
    # is inserted.
    def test_round8_finding_20_paragraph_closes_before_a_definition_item(self):
        self.assert_html_visible("<p hidden>Old<dd>" + LINK, True)
        self.assert_html_visible("<p hidden>Old<dt>" + LINK, True)
        self.assert_html_visible("<p hidden>Old<li>" + LINK, True)
        # The link inside the hidden paragraph stays hidden.
        self.assert_html_visible("<p hidden>" + LINK, False)

    # Finding 21: the namespace follows the integration point of the
    # parent element.
    def test_round8_finding_21_namespace_follows_the_integration_point(self):
        # The HTML integration point of the SVG makes the anchor an HTML
        # anchor.
        self.assert_html_visible(
            '<svg width="200" height="80">'
            '<foreignObject width="200" height="80">'
            + LINK
            + "</foreignObject></svg>",
            True,
        )
        # An `svg` below a MathML element stays a MathML element, so the
        # anchor is no HTML anchor.
        self.assert_html_visible(
            '<math><mrow><svg width="200" height="80">'
            '<foreignObject width="200" height="80">'
            + LINK
            + "</foreignObject></svg></mrow></math>",
            False,
        )
        # A bare MathML anchor is no HTML anchor either.
        self.assert_html_visible("<math>" + LINK + "</math>", False)

    # Finding 22: an SVG anchor does not finish the enclosing HTML
    # anchor.
    def test_round8_finding_22_svg_anchor_keeps_the_html_anchor_open(self):
        self.assert_html_visible(
            f'<a href="mailto:{EMAIL}">Vid80gmx@<svg><a></a></svg>'
            "gmail.com</a>",
            True,
        )
        # An anchor in the SVG namespace is no HTML anchor.
        self.assert_html_visible("<svg>" + LINK + "</svg>", False)

    # Finding 23: the display default of a popover follows the
    # cascade.
    def test_round8_finding_23_popover_display_default(self):
        self.assert_html_visible(
            '<span popover style="display:inline">' + LINK + "</span>", True
        )
        # Without a display declaration the popover stays hidden.
        self.assert_html_visible("<span popover>" + LINK + "</span>", False)

    # Finding 24: an SVG `foreignObject` only renders its children with
    # a nonzero size.
    def test_round8_finding_24_foreign_object_dimensions(self):
        self.assert_html_visible(
            '<svg width="200" height="80">'
            '<foreignObject width="200" height="80">'
            + LINK
            + "</foreignObject></svg>",
            True,
        )
        self.assert_html_visible(
            '<svg width="200" height="80">'
            '<foreignObject width="0" height="80">'
            + LINK
            + "</foreignObject></svg>",
            False,
        )
        # Without dimensions the default size is zero.
        self.assert_html_visible(
            '<svg width="200" height="80"><foreignObject>' + LINK + "</foreignObject></svg>",
            False,
        )

    # Finding 25: a tag inside a link title or destination is not raw
    # HTML.
    def test_round8_finding_25_markdown_link_title_is_not_raw_html(self):
        self.assertEqual(
            VERIFIER_MODULE.markdown_inline_html_ranges(
                '[Docs](/docs "<span>")'
            ),
            [],
        )
        self.assertTrue(
            VERIFIER_MODULE.markdown_inline_html_ranges("<span>text")
        )
        # The link in the next paragraph stays visible.
        self.assert_markdown_visible(
            '[Docs](/docs "<span>")\n\n' + MARKDOWN_LINK + "\n", True
        )
        # A real hidden element still hides the link.
        self.assert_markdown_visible(f"<span hidden>{MARKDOWN_LINK}</span>\n", False)

    # Finding 26: the trailing slash only closes a void element.
    def test_round8_finding_26_markdown_trailing_slash_keeps_the_element_open(self):
        self.assert_markdown_visible(
            f"Contact: <span/> {MARKDOWN_LINK}</span>\n", False
        )
        self.assert_markdown_visible(f"Contact: <br/> {MARKDOWN_LINK}\n", True)

    # Finding 27: only the prefix of the opening container is removed
    # from a raw HTML block.
    def test_round8_finding_27_markdown_raw_block_keeps_its_prefix(self):
        # The second line still holds a `>` after the prefix of the
        # blockquote is removed, so the raw block continues and the link
        # is part of the raw markup.
        self.assert_markdown_visible(
            f"> <div>\n> >\n> {MARKDOWN_LINK}\n", False
        )
        # A line with only the prefix of the container ends the block.
        self.assert_markdown_visible(f"> <div>\n>\n> {MARKDOWN_LINK}\n", True)

    # Finding 28: a decimal character reference of any length decodes
    # without the integer conversion of `html.unescape`.
    def test_round8_finding_28_markdown_decimal_character_reference(self):
        self.assertEqual(
            VERIFIER_MODULE.commonmark_unescape("&#" + "0" * 5000 + "64;"),
            "@",
        )
        self.assertEqual(
            VERIFIER_MODULE.commonmark_unescape("&#" + "9" * 5000 + ";"),
            "\ufffd",
        )
        self.assert_markdown_visible(
            f"[Vid80gmx&#{'0' * 5000}64;gmail.com](mailto:{EMAIL})\n", True
        )
        # A reference outside the Unicode range does not decode to the
        # address.
        self.assert_markdown_visible(
            f"[Vid80gmx&#{'9' * 5000};gmail.com](mailto:{EMAIL})\n", False
        )

    # Finding 1: the positive `foreignObject` fixture needs a nonzero
    # size, otherwise its children never paint.
    def test_round8_finding_01_foreign_object_fixture_needs_a_size(self):
        self.assert_html_visible(
            '<svg width="200" height="80">'
            '<foreignObject width="200" height="80">'
            + LINK
            + "</foreignObject></svg>",
            True,
        )
        self.assert_html_visible(
            '<svg width="200" height="80"><foreignObject>' + LINK + "</foreignObject></svg>",
            False,
        )

    # Finding 2: a polygon with single coordinates is invalid, so the
    # browser ignores it and the link stays visible.
    def test_round8_finding_02_invalid_polygon_fixture_stays_visible(self):
        self.assert_html_visible(
            self.styled("clip-path:polygon(0px, 0px, 0px, 0px, 0px, 0px)"),
            True,
        )
        # The polygon with valid coordinate pairs clips the element away.
        self.assert_html_visible(
            self.styled("clip-path:polygon(0px 0px, 0px 0px, 0px 0px)"), False
        )


if __name__ == "__main__":
    unittest.main()
