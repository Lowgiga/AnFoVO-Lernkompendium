"""Round 10 regressions for the CodeRabbit findings of the round 9 review.

The re-review of PR #17 on the round 9 head `315f1f4e` reported two findings
on the static build verification. Every finding gets a positive and a
negative regression here:

* the positive case keeps the contact link visible, and
* the negative case hides it.

The expectations follow the CSS Values and Units specification for the type
of `calc()` results and the CSS Shapes specification for polygon geometry.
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


def load_verifier():
    """Load the verifier as a module without running its report.

    The script body of the verifier parses the command line while the
    module is loaded. The arguments are replaced with a help request, so
    the load stops after the argument parsing: every function is defined,
    but no report is written.
    """
    spec = importlib.util.spec_from_file_location("verify_build_round10", VERIFIER)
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


class Round10CodeRabbitRegressions(unittest.TestCase):
    """The regressions for the two findings of the round 9 re-review."""

    def assert_html_visible(self, fragment, expected):
        self.assertEqual(
            VERIFIER_MODULE.has_html_contact_link(fragment, EMAIL),
            expected,
            f"unexpected visibility for {fragment!r}",
        )

    def styled(self, style):
        return f'<a style="{style}" href="mailto:{EMAIL}">{EMAIL}</a>'

    # Finding 1: a resolvable calculation has to produce a length. `calc(1)`
    # is a number and cannot be a polygon coordinate, while an expression the
    # evaluator cannot resolve stays valid CSS.
    def test_round10_finding_01_calc_coordinate_type(self):
        # The polygon replaces the circle and has an area, so the element
        # stays visible.
        self.assert_html_visible(
            self.styled(
                "clip-path:circle(0px);"
                "clip-path:polygon(calc(1px) 0px, 100% 0px, 100% 100%, 0px 100%)"
            ),
            True,
        )
        # `calc(1)` resolves to a number, so the polygon is invalid and the
        # browser keeps the circle that clips the element away.
        self.assert_html_visible(
            self.styled(
                "clip-path:circle(0px);"
                "clip-path:polygon(calc(1) 0px, 100% 0px, 100% 100%, 0px 100%)"
            ),
            False,
        )
        self.assertTrue(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(calc(1px) 0px, 100% 0px, 100% 100%, 0px 100%)"
            )
        )
        self.assertFalse(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(calc(1) 0px, 100% 0px, 100% 100%, 0px 100%)"
            )
        )
        # A length in a relative unit is valid CSS even though the
        # evaluator cannot resolve it.
        self.assertTrue(VERIFIER_MODULE.css_length_is_valid("calc(1em)"))
        self.assertTrue(VERIFIER_MODULE.css_length_is_valid("calc(1px)"))
        self.assertFalse(VERIFIER_MODULE.css_length_is_valid("calc(1)"))

    # Finding 2: polygon geometry has to keep its units. Percentages resolve
    # against the reference box while lengths stay absolute, so an axis that
    # mixes them is indeterminate and must not be reported as empty.
    def test_round10_finding_02_polygon_units(self):
        # The triangle has a nonzero area for a 200x100 reference box, so
        # the polygon replaces the circle and the element stays visible.
        self.assert_html_visible(
            self.styled(
                "clip-path:circle(0px);"
                "clip-path:polygon(0em 0em, 100% 100px, 100px 100%)"
            ),
            True,
        )
        # Coincident vertices still enclose no area, so the polygon clips
        # the element away.
        self.assert_html_visible(
            self.styled(
                "clip-path:circle(0px);"
                "clip-path:polygon(0px 0px, 100px 100px, 100px 100px)"
            ),
            False,
        )
        self.assertFalse(
            VERIFIER_MODULE.polygon_path_is_degenerate(
                "0em 0em, 100% 100px, 100px 100%"
            )
        )
        self.assertTrue(
            VERIFIER_MODULE.polygon_path_is_degenerate(
                "0px 0px, 100px 100px, 100px 100px"
            )
        )
        # A zero is zero in every unit and does not make the axis
        # indeterminate.
        self.assertTrue(
            VERIFIER_MODULE.polygon_path_is_degenerate(
                "0% 0%, 100% 100%, 100% 100%"
            )
        )
        # The unit survives the numeric evaluation.
        self.assertEqual(VERIFIER_MODULE.css_length_number("100%"), (100.0, "%"))
        self.assertEqual(VERIFIER_MODULE.css_length_number("0em"), (0.0, ""))


if __name__ == "__main__":
    unittest.main()
