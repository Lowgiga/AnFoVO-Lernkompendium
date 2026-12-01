"""Round 11 regressions for the CodeRabbit finding of the round 10 review.

The re-review of PR #17 on the round 10 head `1457d65` reported one finding
on the static build verification. It gets a positive and a negative
regression here:

* the positive case keeps the contact link visible, and
* the negative case hides it.

The expectation follows the CSS Shapes specification: a negative circle or
ellipse radius is invalid, so the browser drops that declaration and the
earlier valid declaration stays in effect. The verifier is loaded as a
module, so a regression runs without a subprocess and without a temporary
copy of the project.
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
    spec = importlib.util.spec_from_file_location("verify_build_round11", VERIFIER)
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


class Round11CodeRabbitRegressions(unittest.TestCase):
    """The regression for the single finding of the round 10 re-review."""

    def assert_html_visible(self, fragment, expected):
        self.assertEqual(
            VERIFIER_MODULE.has_html_contact_link(fragment, EMAIL),
            expected,
            f"unexpected visibility for {fragment!r}",
        )

    def styled(self, style):
        return f'<a style="{style}" href="mailto:{EMAIL}">{EMAIL}</a>'

    # Finding 1: a negative literal radius makes the declaration invalid.
    # The browser keeps the earlier valid declaration, so the cascade has to
    # discard the negative radius before it selects an effective value.
    def test_round11_finding_01_negative_shape_radius(self):
        # The circle with the negative radius is invalid, so `none` stays
        # in effect and the element remains visible.
        self.assert_html_visible(
            self.styled("clip-path:none;clip-path:circle(-1em)"),
            True,
        )
        # The same rule applies to the two radii of an ellipse.
        self.assert_html_visible(
            self.styled("clip-path:none;clip-path:ellipse(-1em 2em)"),
            True,
        )
        # The earlier valid zero radius stays in effect, so the element is
        # still clipped away.
        self.assert_html_visible(
            self.styled("clip-path:circle(0px);clip-path:circle(-1em)"),
            False,
        )
        self.assertFalse(VERIFIER_MODULE.css_clip_path_is_valid("circle(-1em)"))
        self.assertFalse(
            VERIFIER_MODULE.css_clip_path_is_valid("ellipse(-1px 2px)")
        )
        self.assertFalse(
            VERIFIER_MODULE.css_clip_path_is_valid("ellipse(2px -1px)")
        )
        # A zero radius is valid and still clips the element away.
        self.assertTrue(VERIFIER_MODULE.css_clip_path_is_valid("circle(0px)"))
        self.assertTrue(
            VERIFIER_MODULE.css_clip_path_is_valid("ellipse(0px 2px)")
        )
        self.assertTrue(VERIFIER_MODULE.clip_path_fully_clips("circle(0px)"))
        # Negative polygon coordinates are valid CSS.
        self.assertTrue(
            VERIFIER_MODULE.css_clip_path_is_valid(
                "polygon(-1px -1px, 100% 0px, 0px 100%)"
            )
        )
        # A radius the verifier cannot resolve stays valid CSS.
        self.assertTrue(
            VERIFIER_MODULE.css_clip_path_is_valid("circle(closest-side)")
        )


if __name__ == "__main__":
    unittest.main()
