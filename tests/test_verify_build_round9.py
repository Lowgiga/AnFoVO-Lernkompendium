"""Round 9 regressions for the CodeRabbit findings of the round 8 review.

The re-review of PR #17 on the round 8 head `844a0f45` reported five new
findings on the static build verification. Every finding gets a positive and
a negative regression here:

* the positive case keeps the contact link visible, and
* the negative case hides it.

The expectations follow the rules of the CSS Masking specification, the
rules for the basic shapes of CSS Shapes and the parsing rules of the HTML5
standard. The verifier is loaded as a module, so a regression runs without a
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


def load_verifier():
    """Load the verifier as a module without running its report.

    The script body of the verifier parses the command line while the
    module is loaded. The arguments are replaced with a help request, so
    the load stops after the argument parsing: every function is defined,
    but no report is written.
    """
    spec = importlib.util.spec_from_file_location("verify_build_round9", VERIFIER)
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


class Round9CodeRabbitRegressions(unittest.TestCase):
    """The regressions for the five findings of the round 8 re-review."""

    def assert_html_visible(self, fragment, expected):
        self.assertEqual(
            VERIFIER_MODULE.has_html_contact_link(fragment, EMAIL),
            expected,
            f"unexpected visibility for {fragment!r}",
        )

    def styled(self, style):
        return f'<a style="{style}" href="mailto:{EMAIL}">{EMAIL}</a>'

    # Finding 1: a polygon with a valid geometry that the verifier cannot
    # evaluate is not a malformed declaration. Only the syntax decides
    # whether the browser keeps the declaration.
    def test_round9_finding_01_polygon_with_unsupported_geometry(self):
        # The polygon covers the reference box, so the element stays
        # visible. The circle before it does not clip the element any more.
        self.assert_html_visible(
            self.styled(
                "clip-path:circle(0px);"
                "clip-path:polygon(0em 0em, 100% 0em, 100% 100%, 0em 100%)"
            ),
            True,
        )
        # A polygon with a single coordinate per vertex is malformed. The
        # browser drops the declaration, so the circle clips the element.
        self.assert_html_visible(
            self.styled(
                "clip-path:circle(0px);"
                "clip-path:polygon(0px, 0px, 0px, 0px, 0px, 0px)"
            ),
            False,
        )
        self.assertTrue(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(0em 0em, 100% 0em, 100% 100%, 0em 100%)"
            )
        )
        self.assertFalse(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(0px, 0px, 0px, 0px, 0px, 0px)"
            )
        )
        # A vertex with a single coordinate is malformed as well.
        self.assertFalse(
            VERIFIER_MODULE.css_clip_path_is_valid("polygon(0px 0px, 0px)")
        )
        # A length in a relative unit is valid CSS.
        self.assertTrue(VERIFIER_MODULE.css_length_is_valid("0em"))
        self.assertFalse(VERIFIER_MODULE.css_length_is_valid("bogus"))

    # Finding 2: every component of the `mask` shorthand has to be valid,
    # otherwise the browser drops the whole declaration.
    def test_round9_finding_02_mask_shorthand_components(self):
        # The second declaration has an invalid position, so the browser
        # drops it and keeps the `mask:none` before it.
        self.assert_html_visible(
            self.styled(
                "mask:none;mask:linear-gradient(transparent,transparent) bogus"
            ),
            True,
        )
        # A layer with a valid position and a valid size is kept.
        self.assert_html_visible(
            self.styled(
                "mask:linear-gradient(#000,#000) no-repeat center / cover"
            ),
            True,
        )
        # A transparent layer hides the element.
        self.assert_html_visible(
            self.styled("mask:linear-gradient(transparent,transparent) no-repeat"),
            False,
        )
        self.assertIsNone(
            VERIFIER_MODULE.css_mask_shorthand_layers(
                "linear-gradient(transparent,transparent) bogus"
            )
        )
        self.assertIsNotNone(
            VERIFIER_MODULE.css_mask_shorthand_layers(
                "linear-gradient(#000,#000) no-repeat center / cover"
            )
        )

    # Finding 3: a layer without an image keeps its place in the composite
    # and contributes a transparent black image.
    def test_round9_finding_03_none_layer_keeps_its_operator(self):
        # The transparent layer above the black layer intersects it, so the
        # element is hidden.
        self.assert_html_visible(
            self.styled(
                "mask-image:none,linear-gradient(#000,#000);mask-composite:intersect"
            ),
            False,
        )
        # With the `exclude` composite the transparent layer changes
        # nothing, so the element stays visible.
        self.assert_html_visible(
            self.styled(
                "mask-image:none,linear-gradient(#000,#000);mask-composite:exclude"
            ),
            True,
        )
        # A mask without any image does not mask the element.
        self.assert_html_visible(self.styled("mask-image:none"), True)

    # Finding 4: the HTML parser leaves the foreign content at these tags
    # and handles them with the rules of the HTML document.
    def test_round9_finding_04_foreign_content_breakout(self):
        # The `div` leaves the SVG, so the anchor is an HTML anchor.
        self.assert_html_visible("<svg><g><div>" + LINK + "</div></g></svg>", True)
        # A hidden element hides the link as well.
        self.assert_html_visible(
            "<svg><g><div hidden>" + LINK + "</div></g></svg>", False
        )
        # A direct SVG anchor stays a foreign element.
        self.assert_html_visible("<svg>" + LINK + "</svg>", False)
        # An anchor in a MathML element stays a foreign element as well.
        self.assert_html_visible("<math>" + LINK + "</math>", False)

    # Finding 5: a rollback to the user agent stylesheet restores the
    # `display:none` of a popover that is not shown.
    def test_round9_finding_05_popover_display_rollback(self):
        # `display:revert` restores the `display:none` of the user agent
        # stylesheet, so the popover stays hidden.
        self.assert_html_visible(
            '<span popover style="display:revert">' + LINK + "</span>", False
        )
        # An author value keeps the popover visible.
        self.assert_html_visible(
            '<span popover style="display:inline">' + LINK + "</span>", True
        )
        # Without a display declaration the popover stays hidden.
        self.assert_html_visible("<span popover>" + LINK + "</span>", False)


if __name__ == "__main__":
    unittest.main()
