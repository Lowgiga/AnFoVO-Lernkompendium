from pathlib import Path
from html import unescape
from html.entities import html5
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
HTML_BYTES = (ROOT / "index.html").read_bytes()
ANDROID_ASSETS = ROOT / "android" / "app" / "src" / "main" / "assets"
HTML_TITLE = re.search(r"<title>(.*?)</title>", HTML, re.S).group(1).strip()
DATA_VERSION = re.search(r'var DATA = \{"version":\s*"([^"]+)"', HTML).group(1)
MANIFEST = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
MANIFEST_VERSION = MANIFEST.get("version", "")
SW = (ROOT / "sw.js").read_text(encoding="utf-8")
SW_VERSION = re.search(r"var VERSION = '([^']+)'", SW).group(1)
PKG_VERSION = json.loads(
    (ROOT / "tests" / "package.json").read_text(encoding="utf-8")
).get("version", "")
ANDROID_HTML = ANDROID_ASSETS / "index.html"
PWA_FILES = (
    "manifest.json",
    "sw.js",
    "icon-192.png",
    "icon-512.png",
    "icon-512-maskable.png",
)
IMPRESSUM_FILE = ROOT / "IMPRESSUM.md"
IMPRESSUM_MD = (
    IMPRESSUM_FILE.read_text(encoding="utf-8") if IMPRESSUM_FILE.is_file() else ""
)
PROVIDER_NAME = "Lowgiga"
PROVIDER_ADDRESS = "New York 11354 USA"
CONTACT_EMAIL = "Vid80gmx@gmail.com"
SERVICE_WORKER_BUILD = "web-pwa-2.9.5-legal.1"
PLACEHOLDER = "[vor Veröffentlichung ergänzen: Name, Anschrift, Kontakt]"
JS = (ROOT / "algorithm" / "robot-navigation.js").read_text(encoding="utf-8").strip()
ARCHITECTURE = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")

CSS_WIDE_KEYWORDS = {"inherit", "initial", "revert", "revert-layer", "unset"}


def css_calc_value(token):
    """Return the typed numeric value of a token, or None when it has none.

    The value keeps its unit: a length stays a length, so a property can
    reject a calculation that resolves to the wrong type.
    """
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(px|%)?", token)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    return number, match.group(2) or ""


def css_calc_operators_are_spaced(expression):
    """Return whether the `+` and `-` operators have whitespace around them.

    The CSS syntax requires the whitespace around an addition or a
    subtraction, so `calc(1-1)` is invalid while `calc(1 - 1)` is not.
    """
    for match in re.finditer(r"[+\-]", expression):
        index = match.start()
        if index == 0:
            # A leading sign belongs to the number.
            continue
        if index == len(expression) - 1:
            # A trailing operator cannot be evaluated anyway.
            continue
        before = expression[index - 1]
        after = expression[index + 1]
        if before.isspace() and after.isspace():
            continue
        return False
    return True


def css_calc_term(term):
    """Evaluate one term of a `calc()` expression and keep its type."""
    factors = re.split(r"([*/])", term)
    if len(factors) % 2 == 0:
        # A dangling operator cannot be evaluated.
        return None
    value = css_calc_value(factors[0])
    if value is None:
        return None
    for index in range(1, len(factors), 2):
        operator = factors[index]
        right = css_calc_value(factors[index + 1])
        if right is None:
            return None
        if operator == "*":
            if value[1] and right[1]:
                # Two lengths cannot be multiplied.
                return None
            if value[1]:
                value = (value[0] * right[0], value[1])
            else:
                value = (value[0] * right[0], right[1])
        else:
            if right[1]:
                # Only a number can be a divisor.
                return None
            if right[0] == 0:
                return None
            value = (value[0] / right[0], value[1])
    return value


def css_calc_expression(expression):
    """Evaluate a `calc()` expression and keep the type of its result.

    Browsers resolve `calc(1px - 1px)` to a zero length, so a clip path or
    a filter that uses such an expression has the same effect as the plain
    zero value. A property that only accepts a number rejects the length.
    """
    expression = (expression or "").strip()
    if not expression:
        return None
    if not css_calc_operators_are_spaced(expression):
        # The browser ignores the whole declaration.
        return None
    compact = re.sub(r"\s+", "", expression)
    terms = re.findall(r"[+-]?[^+-]+", compact)
    if "".join(terms) != compact:
        return None
    total = 0.0
    unit = None
    for term in terms:
        value = css_calc_term(term)
        if value is None:
            return None
        if unit is None:
            unit = value[1]
        elif unit != value[1]:
            # A number and a length cannot be added.
            return None
        total += value[0]
    return total, unit or ""


def css_opacity_number(value):
    value = value.strip().lower()
    value = re.sub(r"!\s*important\s*$", "", value).strip()
    if value.startswith("calc(") and value.endswith(")"):
        result = css_calc_expression(value[5:-1])
        if result is None:
            return None
        number, unit = result
        if unit == "px":
            # A length is not a valid opacity.
            return None
        return number
    if value.endswith("%"):
        value = value[:-1].strip()
        try:
            return float(value) / 100.0
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


def css_opacity_is_fully_transparent(value):
    number = css_opacity_number(value)
    return number is not None and number <= 0.0


def css_alpha_number(value):
    """Return a CSS alpha component as a number, or None when it has none."""
    value = (value or "").strip()
    try:
        if value.endswith("%"):
            number = float(value[:-1].strip()) / 100.0
        else:
            number = float(value)
    except ValueError:
        return None
    # Alpha values outside the valid range are clamped to it.
    return min(1.0, max(0.0, number))


def css_color_alpha(value):
    """Return the alpha component of a CSS color, or None when it is unknown."""
    value = re.sub(
        r"!\s*important\s*$", "", (value or "").strip(), flags=re.IGNORECASE
    ).strip().lower()
    if value == "transparent":
        return 0.0

    hexadecimal = re.fullmatch(r"#([0-9a-f]{3,8})", value)
    if hexadecimal:
        digits = hexadecimal.group(1)
        if len(digits) == 4:
            # The last nibble carries the alpha value.
            return int(digits[-1], 16) / 15.0
        if len(digits) == 8:
            return int(digits[-2:], 16) / 255.0
        return 1.0

    functional = re.fullmatch(r"(?:rgba?|hsla?)\((.*)\)", value, re.DOTALL)
    if functional:
        components = functional.group(1).strip()
        if "/" in components:
            # The modern space-separated syntax carries the alpha after a
            # slash: `rgb(0 0 0 / 0)`.
            return css_alpha_number(components.rsplit("/", 1)[1].strip())
        if components.count(",") == 3:
            # The legacy syntax carries the alpha as a fourth component.
            return css_alpha_number(components.rsplit(",", 1)[1].strip())
        if components.count(",") in (0, 2):
            # `rgb(1 2 3)` and `rgb(1, 2, 3)` have no alpha component.
            return 1.0
        return None

    modern = re.fullmatch(
        r"(?:color|hwb|lab|lch|oklab|oklch)\((.*)\)", value, re.DOTALL
    )
    if modern:
        # The CSS Color 4 functions accept an optional alpha component after
        # a slash: `color(srgb 0 0 0 / 0)`.
        components = modern.group(1).strip()
        if "/" not in components:
            return 1.0
        return css_alpha_number(components.rsplit("/", 1)[1].strip())

    if value in CSS_NAMED_COLORS:
        return 1.0
    return None


def css_color_is_transparent(value):
    """Return whether a CSS color paints nothing at all."""
    alpha = css_color_alpha(value)
    return alpha is not None and alpha <= 0.0


CSS_NAMED_COLORS = set(
    """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black
    blanchedalmond blue blueviolet brown burlywood cadetblue chartreuse
    chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan
    darkgoldenrod darkgray darkgreen darkgrey darkkhaki darkmagenta
    darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
    darkslateblue darkslategray darkslategrey darkturquoise darkviolet
    deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite
    forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green
    greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender
    lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
    lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
    lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue
    lightyellow lime limegreen linen magenta maroon mediumaquamarine
    mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue
    mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream
    mistyrose moccasin navajowhite navy oldlace olive olivedrab orange
    orangered orchid palegoldenrod palegreen paleturquoise palevioletred
    papayawhip peachpuff peru pink plum powderblue purple rebeccapurple red
    rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna
    silver skyblue slateblue slategray slategrey snow springgreen steelblue tan
    teal thistle tomato turquoise violet wheat white whitesmoke yellow
    yellowgreen
    """.split()
)
CSS_COLOR_FUNCTIONS = {
    "color",
    "color-mix",
    "env",
    "hsl",
    "hsla",
    "hwb",
    "lab",
    "lch",
    "light-dark",
    "oklab",
    "oklch",
    "rgb",
    "rgba",
    "var",
}
CSS_DISPLAY_KEYWORDS = {
    "block",
    "contents",
    "flow",
    "flow-root",
    "flex",
    "grid",
    "inline",
    "inline-block",
    "inline-flex",
    "inline-grid",
    "inline-list-item",
    "inline-table",
    "list-item",
    "none",
    "ruby",
    "ruby-base",
    "ruby-base-container",
    "ruby-text",
    "ruby-text-container",
    "run-in",
    "table",
    "table-caption",
    "table-cell",
    "table-column",
    "table-column-group",
    "table-footer-group",
    "table-header-group",
    "table-row",
    "table-row-group",
}
CSS_FILTER_FUNCTIONS = {
    "blur",
    "brightness",
    "contrast",
    "drop-shadow",
    "env",
    "grayscale",
    "hue-rotate",
    "invert",
    "opacity",
    "saturate",
    "sepia",
    "url",
    "var",
}
CSS_CLIP_PATH_FUNCTIONS = {
    "circle",
    "ellipse",
    "env",
    "inset",
    "path",
    "polygon",
    "url",
    "var",
}
CSS_MASK_IMAGE_FUNCTIONS = {
    "conic-gradient",
    "element",
    "env",
    "image",
    "linear-gradient",
    "radial-gradient",
    "repeating-conic-gradient",
    "repeating-linear-gradient",
    "repeating-radial-gradient",
    "url",
    "var",
}
CSS_MASK_GRADIENT_FUNCTIONS = {
    "conic-gradient",
    "linear-gradient",
    "radial-gradient",
    "repeating-conic-gradient",
    "repeating-linear-gradient",
    "repeating-radial-gradient",
}
CSS_MASK_COMPOSITE_OPERATORS = {
    "add",
    "exclude",
    "intersect",
    "subtract",
}
CSS_MASK_REPEAT_KEYWORDS = {
    "no-repeat",
    "repeat",
    "repeat-x",
    "repeat-y",
    "round",
    "space",
}
CSS_MASK_REPEAT_DEFAULT = "repeat"
CSS_MASK_POSITION_DEFAULT = "0% 0%"
CSS_MASK_SIZE_DEFAULT = "auto"
CSS_MASK_POSITION_KEYWORDS = {"bottom", "center", "left", "right", "top"}
CSS_MASK_SIZE_KEYWORDS = {"auto", "contain", "cover"}
# Keywords of the `mask` shorthand that are neither an image, a position nor
# a size.
CSS_MASK_SHORTHAND_KEYWORDS = {
    "alpha",
    "border-box",
    "content-box",
    "fill-box",
    "luminance",
    "match-source",
    "no-clip",
    "padding-box",
    "stroke-box",
    "view-box",
}
# The units of a CSS length. A length in a relative unit is valid CSS even
# when its numeric value is unknown here.
CSS_LENGTH_UNITS = {
    "%",
    "ch",
    "cm",
    "em",
    "ex",
    "in",
    "mm",
    "pc",
    "pt",
    "px",
    "q",
    "rem",
    "vh",
    "vmax",
    "vmin",
    "vw",
}
# The functions that may stand for a length.
CSS_LENGTH_FUNCTIONS = {"calc", "clamp", "env", "max", "min", "var"}
CSS_GRADIENT_NON_COLOR_KEYWORDS = {
    "at",
    "bottom",
    "center",
    "circle",
    "closest-side",
    "conic",
    "corners",
    "ellipse",
    "farthest-corner",
    "farthest-side",
    "from",
    "in",
    "left",
    "out",
    "right",
    "to",
    "top",
}


def css_function_arguments(value):
    """Return function calls in a CSS value, or None for invalid syntax."""
    calls = []
    index = 0
    while index < len(value):
        if value[index].isspace():
            index += 1
            continue
        name_match = re.match(r"[-A-Za-z_][-\w]*", value[index:])
        if not name_match:
            return None
        name = name_match.group(0).lower()
        index += name_match.end()
        if index >= len(value) or value[index] != "(":
            return None
        depth = 1
        argument_start = index + 1
        index += 1
        while index < len(value) and depth:
            if value[index] == "(":
                depth += 1
            elif value[index] == ")":
                depth -= 1
            index += 1
        if depth:
            return None
        calls.append((name, value[argument_start : index - 1].strip()))
    return calls


def css_display_is_valid(value):
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS:
        return True
    tokens = value.split()
    return bool(tokens) and all(token in CSS_DISPLAY_KEYWORDS for token in tokens)


def css_filter_is_valid(value):
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS or value == "none":
        return True
    calls = css_function_arguments(value)
    if not calls:
        return False
    for name, arguments in calls:
        if name not in CSS_FILTER_FUNCTIONS or not arguments:
            return False
        if name == "opacity" and css_opacity_number(arguments) is None:
            return False
    return True


def css_length_is_valid(value):
    """Return whether a value is a CSS length or percentage.

    The value does not have to be resolvable: a length in a relative unit is
    valid CSS even when its numeric value is unknown here.
    """
    value = (value or "").strip().lower()
    if not value:
        return False
    match = re.fullmatch(r"([a-z-]+)\((.*)\)", value, re.DOTALL)
    if match:
        name = match.group(1)
        arguments = match.group(2).strip()
        if name not in CSS_LENGTH_FUNCTIONS or not arguments:
            return False
        if name == "calc":
            # A resolvable calculation has to produce a length. `calc(1)`
            # is a number and cannot stand where a length belongs. An
            # expression the evaluator cannot resolve stays valid CSS.
            result = css_calc_expression(arguments)
            if result is not None and not result[1]:
                return False
        return True
    number = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))([a-z%]*)?", value)
    if not number:
        return False
    unit = number.group(2) or ""
    if not unit:
        # A number without a unit is only a length when it is zero.
        return float(number.group(1)) == 0.0
    return unit in CSS_LENGTH_UNITS


def css_polygon_is_valid(arguments):
    """Return whether the arguments of a polygon are valid CSS.

    Only the syntax decides whether the browser keeps the declaration: a
    polygon in a relative unit is valid even when its geometry cannot be
    evaluated here. A vertex needs exactly one pair of coordinates.
    """
    arguments = (arguments or "").strip()
    for fill_rule in ("nonzero", "evenodd"):
        prefix = fill_rule + ","
        if arguments.lower().startswith(prefix):
            arguments = arguments[len(prefix) :].strip()
            break
    if arguments.count("(") != arguments.count(")"):
        return False
    parts = split_css_top_level(arguments, keep_empty=True)
    if not parts:
        return False
    for part in parts:
        tokens = css_layer_tokens(part)
        if len(tokens) != 2:
            # A vertex needs exactly one pair of coordinates. The browser
            # ignores a declaration that separates the coordinates with a
            # comma instead.
            return False
        if not all(css_length_is_valid(token) for token in tokens):
            return False
    return True


def css_clip_path_is_valid(value):
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS or value == "none":
        return True
    calls = css_function_arguments(value)
    if not calls:
        return False
    for name, arguments in calls:
        if name not in CSS_CLIP_PATH_FUNCTIONS or not arguments:
            return False
        if name == "polygon" and not css_polygon_is_valid(arguments):
            # The browser ignores a polygon whose vertices are malformed.
            return False
        if name in {"circle", "ellipse"}:
            # A negative radius is invalid CSS. The browser drops the whole
            # declaration, so an earlier valid declaration stays in effect.
            # A radius the verifier cannot resolve stays valid CSS.
            radii = css_shape_radii(arguments)
            if radii is not None and any(radius < 0.0 for radius in radii):
                return False
    return True


def css_mask_image_layers_are_valid(layers):
    """Return whether every `mask-image` layer is a valid image value."""
    for layer in layers:
        if not layer:
            # An empty item makes the whole declaration invalid.
            return False
        if layer == "none":
            # A layer without an image contributes nothing to the mask.
            continue
        calls = css_function_arguments(layer)
        if not calls:
            return False
        if not all(
            name in CSS_MASK_IMAGE_FUNCTIONS and arguments
            for name, arguments in calls
        ):
            return False
    return True


def css_mask_is_valid(value):
    """Return whether a `mask-image` declaration is valid CSS."""
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS or value == "none":
        return True
    layers = split_css_top_level(value, keep_empty=True)
    if not layers:
        return False
    return css_mask_image_layers_are_valid(layers)


def css_mask_shorthand_layers(value):
    """Return the layers of a `mask` shorthand, or None when it is invalid.

    Every layer may carry its own composite operator. A layer without one
    uses `add`, the value the shorthand resets the property to.
    """
    layers = split_css_top_level(value, keep_empty=True)
    if not layers:
        return None
    parsed = []
    for layer in layers:
        tokens = css_layer_tokens(layer)
        if not tokens:
            # An empty item makes the whole declaration invalid.
            return None
        image = None
        operator = "add"
        repeat = CSS_MASK_REPEAT_DEFAULT
        position = CSS_MASK_POSITION_DEFAULT
        size = CSS_MASK_SIZE_DEFAULT
        for token in tokens:
            lowered = token.lower()
            if lowered in CSS_MASK_COMPOSITE_OPERATORS:
                operator = lowered
                continue
            if lowered in CSS_MASK_REPEAT_KEYWORDS:
                repeat = lowered
                continue
            if image is None and (
                lowered == "none" or css_function_arguments(token)
            ):
                image = lowered if lowered == "none" else token
                continue
        if image is None:
            return None
        if image != "none":
            calls = css_function_arguments(image)
            if (
                not calls
                or calls[0][0] not in CSS_MASK_IMAGE_FUNCTIONS
                or not calls[0][1]
            ):
                return None
        # The position and the size follow the image.
        rest = [
            token
            for token in tokens
            if token != image
            and token.lower() not in CSS_MASK_COMPOSITE_OPERATORS
            and token.lower() not in CSS_MASK_REPEAT_KEYWORDS
        ]
        if "/" in rest:
            separator = rest.index("/")
            position_tokens = rest[:separator]
            size_tokens = rest[separator + 1 :]
        else:
            position_tokens = rest
            size_tokens = []
        # Every remaining component has to be valid, otherwise the browser
        # drops the whole declaration.
        if not css_mask_position_is_valid(position_tokens):
            return None
        if not css_mask_size_is_valid(size_tokens):
            return None
        if position_tokens:
            position = " ".join(position_tokens)
        if size_tokens:
            size = " ".join(size_tokens)
        parsed.append((image, operator, repeat, position, size))
    return parsed


def css_mask_position_is_valid(tokens):
    """Return whether the tokens are a valid `mask-position`."""
    for token in tokens:
        lowered = token.lower()
        if (
            lowered in CSS_MASK_POSITION_KEYWORDS
            or lowered in CSS_MASK_SHORTHAND_KEYWORDS
        ):
            continue
        if not css_length_is_valid(token):
            return False
    return True


def css_mask_size_is_valid(tokens):
    """Return whether the tokens are a valid `mask-size`."""
    for token in tokens:
        lowered = token.lower()
        if (
            lowered in CSS_MASK_SIZE_KEYWORDS
            or lowered in CSS_MASK_SHORTHAND_KEYWORDS
        ):
            continue
        if not css_length_is_valid(token):
            return False
    return True


def css_mask_shorthand_is_valid(value):
    """Return whether a `mask` shorthand declaration is valid CSS."""
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS or value == "none":
        return True
    return css_mask_shorthand_layers(value) is not None


def css_mask_composite_is_valid(value):
    """Return whether a `mask-composite` declaration is valid CSS."""
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS:
        return True
    operators = split_css_top_level(value, keep_empty=True)
    if not operators:
        return False
    return all(
        operator in CSS_MASK_COMPOSITE_OPERATORS for operator in operators
    )


def css_color_is_valid(value):
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS:
        return True
    if value in {"currentcolor", "transparent"}:
        return True
    if value in CSS_NAMED_COLORS:
        return True
    if re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})", value):
        return True
    calls = css_function_arguments(value)
    if not calls:
        return False
    return all(
        name in CSS_COLOR_FUNCTIONS and arguments
        for name, arguments in calls
    )


def css_mask_geometry_is_valid(property_name, value):
    """Return whether a mask geometry declaration is valid CSS."""
    value = value.strip().lower()
    if value in CSS_WIDE_KEYWORDS:
        return True
    items = split_css_top_level(value, keep_empty=True)
    if not items or any(not item for item in items):
        return False
    if property_name == "mask-repeat":
        for item in items:
            tokens = item.split()
            if not tokens or any(
                token not in CSS_MASK_REPEAT_KEYWORDS for token in tokens
            ):
                return False
    return True


def css_declaration_is_valid(property_name, value):
    property_name = property_name.strip().lower()
    value = value.strip()
    if property_name == "display":
        return css_display_is_valid(value)
    if property_name == "visibility":
        return value.strip().lower() in {
            "collapse",
            "hidden",
            "visible",
            *CSS_WIDE_KEYWORDS,
        }
    if property_name == "content-visibility":
        return value.strip().lower() in {
            "auto",
            "hidden",
            "visible",
            *CSS_WIDE_KEYWORDS,
        }
    if property_name == "opacity":
        return (
            value.strip().lower() in CSS_WIDE_KEYWORDS
            or css_opacity_number(value) is not None
        )
    if property_name == "filter":
        return css_filter_is_valid(value)
    if property_name == "clip-path":
        return css_clip_path_is_valid(value)
    if property_name == "mask":
        return css_mask_shorthand_is_valid(value)
    if property_name == "mask-image":
        return css_mask_is_valid(value)
    if property_name == "mask-composite":
        return css_mask_composite_is_valid(value)
    if property_name in {"mask-size", "mask-position", "mask-repeat"}:
        return css_mask_geometry_is_valid(property_name, value)
    if property_name in {"color", "-webkit-text-fill-color"}:
        return css_color_is_valid(value)
    return False


def inline_style_declarations(style):
    style = re.sub(r"/\*.*?\*/", "", style or "", flags=re.S)
    declarations = []
    for declaration in style.split(";"):
        if ":" not in declaration:
            continue
        property_name, value = declaration.split(":", 1)
        property_name = property_name.strip().lower()
        value = value.strip()
        if not property_name or not value:
            continue
        important = bool(re.search(r"!\s*important\s*$", value, re.IGNORECASE))
        if important:
            value = re.sub(r"!\s*important\s*$", "", value, flags=re.IGNORECASE)
            value = value.strip()
        declarations.append((property_name, value, important))
    return declarations


def effective_inline_style(style):
    normal = {}
    important = {}
    for property_name, value, is_important in inline_style_declarations(style):
        if not css_declaration_is_valid(property_name, value):
            # Invalid declarations are discarded by the CSS parser and must
            # not replace an earlier valid declaration during cascade.
            continue
        declarations = important if is_important else normal
        declarations[property_name] = value
        if property_name == "mask":
            # The `mask` shorthand sets the mask image and the composite
            # operator of every layer and resets the other mask longhands.
            layers = css_mask_shorthand_layers(value)
            if layers is None:
                # A CSS-wide keyword resets every mask longhand.
                declarations["mask-image"] = "none"
                declarations["mask-composite"] = "add"
                declarations["mask-repeat"] = CSS_MASK_REPEAT_DEFAULT
                declarations["mask-position"] = CSS_MASK_POSITION_DEFAULT
                declarations["mask-size"] = CSS_MASK_SIZE_DEFAULT
            else:
                declarations["mask-image"] = ",".join(
                    image for image, _, _, _, _ in layers
                )
                declarations["mask-composite"] = ",".join(
                    operator for _, operator, _, _, _ in layers
                )
                declarations["mask-repeat"] = ",".join(
                    repeat for _, _, repeat, _, _ in layers
                )
                declarations["mask-position"] = ",".join(
                    position for _, _, _, position, _ in layers
                )
                declarations["mask-size"] = ",".join(
                    size for _, _, _, _, size in layers
                )
    effective = dict(normal)
    effective.update(important)
    return effective


def filter_has_zero_opacity(value):
    for match in re.finditer(
        r"(?:^|[,\s])opacity\s*\(\s*(calc\([^)]*\)|[^)]*)\)",
        value.lower(),
    ):
        if css_opacity_is_fully_transparent(match.group(1).strip()):
            return True
    return False


def css_length_number(value):
    """Return `(number, unit)` of a CSS length, or None if it has none.

    The unit is kept because geometry can only be compared when both axes
    resolve against the same reference. A zero length is zero in every
    unit, so it is reported as a unitless zero.
    """
    value = (value or "").strip()
    if value.startswith("calc(") and value.endswith(")"):
        result = css_calc_expression(value[5:-1])
        if result is None or not result[1]:
            # An unresolved expression has no number here, and a number is
            # not a length.
            return None
        return result
    match = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))([a-z%]*)",
        value,
        re.IGNORECASE,
    )
    if not match:
        return None
    unit = match.group(2).lower()
    if unit and unit not in CSS_LENGTH_UNITS:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    if number == 0.0:
        # A zero length is zero in every unit; the unit cannot change it.
        return 0.0, ""
    if not unit:
        # A nonzero number without a unit is not a length.
        return None
    return number, unit


def split_css_top_level(value, separator=",", keep_empty=False):
    """Split a CSS value on a separator that is not inside parentheses."""
    parts = []
    current = []
    depth = 0
    quote = None
    for character in value or "":
        if quote:
            current.append(character)
            if character == quote:
                quote = None
            continue
        if character in "\"'":
            quote = character
            current.append(character)
            continue
        if character == "(":
            depth += 1
        elif character == ")":
            depth = max(0, depth - 1)
        if character == separator and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(character)
    parts.append("".join(current))
    if keep_empty:
        return [part.strip() for part in parts]
    return [part.strip() for part in parts if part.strip()]


def css_layer_tokens(layer):
    """Split a CSS layer into whitespace-separated tokens."""
    tokens = []
    current = []
    depth = 0
    for character in layer or "":
        if character == "(":
            depth += 1
        elif character == ")":
            depth = max(0, depth - 1)
        if character.isspace() and depth == 0:
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(character)
    if current:
        tokens.append("".join(current))
    return tokens


def css_polygon_vertices(arguments):
    """Return the vertices of a polygon, or None when the syntax is invalid.

    Every vertex consists of exactly one pair of coordinates. The two
    coordinates of a vertex are separated by whitespace, the vertices by a
    comma. A leading fill rule is not a vertex.
    """
    arguments = (arguments or "").strip()
    for fill_rule in ("nonzero", "evenodd"):
        prefix = fill_rule + ","
        if arguments.lower().startswith(prefix):
            arguments = arguments[len(prefix) :].strip()
            break
    if "(" in arguments or ")" in arguments:
        # A nested function cannot be evaluated here.
        return None
    parts = split_css_top_level(arguments, keep_empty=True)
    if not parts:
        return None
    vertices = []
    for part in parts:
        tokens = part.split()
        if len(tokens) != 2:
            # A vertex needs exactly one pair of coordinates. The browser
            # ignores a declaration that separates the coordinates with a
            # comma instead.
            return None
        coordinates = []
        for token in tokens:
            coordinate = css_length_number(token)
            if coordinate is None:
                return None
            coordinates.append(coordinate)
        vertices.append((coordinates[0], coordinates[1]))
    return vertices


def polygon_axis_units_are_comparable(coordinates):
    """Return whether one polygon axis resolves against one reference.

    A zero is zero in every unit, so it does not decide the unit of the
    axis. Percentages resolve against the reference box while lengths stay
    absolute: an axis that mixes them cannot be evaluated here.
    """
    units = {unit for number, unit in coordinates if number != 0.0}
    return len(units) <= 1


def polygon_path_is_degenerate(arguments):
    """Return whether a polygon path encloses no area at all.

    A polygon whose coordinates mix percentages and lengths has no area
    the verifier can determine, so it is not reported as empty.
    """
    vertices = css_polygon_vertices(arguments)
    if vertices is None:
        return False
    if len(vertices) < 3:
        # Fewer than three vertices cannot enclose an area.
        return True
    x_coordinates = [vertex[0] for vertex in vertices]
    y_coordinates = [vertex[1] for vertex in vertices]
    if not polygon_axis_units_are_comparable(
        x_coordinates
    ) or not polygon_axis_units_are_comparable(y_coordinates):
        return False
    # The signed area of a self-intersecting polygon can cancel out even
    # though the shape covers an area. The sum of the triangle areas shows
    # that such a polygon encloses something.
    area = 0.0
    first_x, first_y = x_coordinates[0][0], y_coordinates[0][0]
    for index in range(1, len(vertices) - 1):
        second_x = x_coordinates[index][0]
        second_y = y_coordinates[index][0]
        third_x = x_coordinates[index + 1][0]
        third_y = y_coordinates[index + 1][0]
        area += abs(
            (second_x - first_x) * (third_y - first_y)
            - (third_x - first_x) * (second_y - first_y)
        ) / 2.0
    return area < 1e-9


def css_shape_radius(value):
    """Return the radius of a basic shape, or None when it has none."""
    value = (value or "").strip()
    if not value:
        return None
    if value.lower() in {"closest-side", "farthest-side"}:
        return None
    coordinate = css_length_number(value)
    if coordinate is None:
        return None
    return coordinate[0]


def css_shape_radii(arguments):
    """Return the radii of a basic shape, or None when they cannot be read.

    The optional position after the `at` keyword is not a radius.
    """
    arguments = (arguments or "").strip()
    position = re.search(r"\bat\b", arguments)
    if position:
        arguments = arguments[: position.start()].strip()
    tokens = css_layer_tokens(arguments)
    if not tokens or len(tokens) > 2:
        return None
    radii = []
    for token in tokens:
        radius = css_shape_radius(token)
        if radius is None:
            return None
        radii.append(radius)
    return radii


def css_function_call_arguments(value, name):
    """Return the balanced arguments of a function call, or None."""
    match = re.match(rf"\s*{re.escape(name)}\s*\(", value or "")
    if not match:
        return None
    depth = 0
    quote = None
    for index in range(match.end() - 1, len(value)):
        character = value[index]
        if quote:
            if character == quote:
                quote = None
            continue
        if character in "\"'":
            quote = character
            continue
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                return value[match.end() : index]
    return None


def clip_path_fully_clips(value):
    value = (value or "").strip().lower()
    match = re.fullmatch(r"inset\s*\(([^)]*)\)", value)
    if match:
        parts = [part.strip() for part in match.group(1).split()]
        if not parts or any(not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)%", part) for part in parts):
            return False
        numbers = [float(part[:-1]) for part in parts]
        if len(numbers) == 1:
            top = right = bottom = left = numbers[0]
        elif len(numbers) == 2:
            top = bottom = numbers[0]
            right = left = numbers[1]
        elif len(numbers) == 3:
            top, right, bottom = numbers
            left = right
        elif len(numbers) == 4:
            top, right, bottom, left = numbers
        else:
            return False
        return top + bottom >= 100.0 or left + right >= 100.0
    arguments = css_function_call_arguments(value, "circle")
    if arguments is not None:
        # A circle with a zero radius has no area and clips the element away.
        radii = css_shape_radii(arguments)
        if radii is None or len(radii) != 1:
            return False
        return radii[0] <= 0.0
    arguments = css_function_call_arguments(value, "ellipse")
    if arguments is not None:
        radii = css_shape_radii(arguments)
        if radii is None:
            return False
        # An ellipse with one zero radius has no area either.
        return any(radius <= 0.0 for radius in radii)
    arguments = css_function_call_arguments(value, "polygon")
    if arguments is not None:
        # A degenerate polygon encloses no area and clips the element away.
        return polygon_path_is_degenerate(arguments)
    return False


def css_mask_layer_alpha(layer):
    """Return the alpha of a mask layer, or None when it cannot be determined."""
    layer = (layer or "").strip().lower()
    if layer in {"none", "transparent"}:
        # A layer without an image contributes nothing to the mask.
        return 0.0
    match = re.fullmatch(r"([a-z-]+)\((.*)\)", layer, re.DOTALL)
    if not match:
        return None
    if match.group(1) not in CSS_MASK_GRADIENT_FUNCTIONS:
        return None
    alphas = []
    for part in split_css_top_level(match.group(2)):
        for token in css_layer_tokens(part):
            if token in CSS_GRADIENT_NON_COLOR_KEYWORDS:
                continue
            alpha = css_color_alpha(token)
            if alpha is None:
                if re.fullmatch(
                    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:%|deg|grad|rad|turn)?",
                    token,
                ):
                    # A stop position or a gradient angle is not a color.
                    continue
                return None
            alphas.append(alpha)
    if not alphas:
        return None
    if all(alpha <= 0.0 for alpha in alphas):
        return 0.0
    if all(alpha >= 1.0 for alpha in alphas):
        return 1.0
    return None


def css_mask_composite_alpha(operator, source, backdrop):
    """Composite one mask layer onto the layers below it.

    A result of None means that the coverage cannot be determined. A known
    zero wins over an unknown input, so an intersection with a transparent
    layer stays transparent.
    """
    if operator == "add":
        if source == 0.0:
            return backdrop
        if backdrop == 0.0:
            return source
        if source == 1.0 or backdrop == 1.0:
            return 1.0
        return None
    if operator == "subtract":
        if source == 0.0 or backdrop == 1.0:
            return 0.0
        if backdrop == 0.0:
            return source
        if source == 1.0:
            return None if backdrop is None else 1.0 - backdrop
        return None
    if operator == "intersect":
        if source == 0.0 or backdrop == 0.0:
            return 0.0
        if source == 1.0:
            return backdrop
        if backdrop == 1.0:
            return source
        return None
    if operator == "exclude":
        if source == 0.0:
            return backdrop
        if backdrop == 0.0:
            return source
        if source == 1.0:
            return None if backdrop is None else 1.0 - backdrop
        if backdrop == 1.0:
            return None if source is None else 1.0 - source
        return None
    return None


def css_mask_layer_geometry(effective, index):
    """Return the geometry of one mask layer.

    The result is empty when the layer covers the element uniformly.
    """
    parts = []
    for name, default in (
        ("mask-size", CSS_MASK_SIZE_DEFAULT),
        ("mask-position", CSS_MASK_POSITION_DEFAULT),
        ("mask-repeat", CSS_MASK_REPEAT_DEFAULT),
    ):
        value = effective.get(name)
        if value is None:
            continue
        items = split_css_top_level(value, keep_empty=True)
        if not items:
            continue
        item = items[index % len(items)].strip().lower()
        item = " ".join(item.split())
        if item in CSS_WIDE_KEYWORDS:
            # A CSS-wide keyword restores the initial value.
            item = default
        if item and item != default:
            parts.append(f"{name}:{item}")
    return " ".join(parts)


def style_mask_fully_clips(effective):
    """Return whether the composed CSS mask hides the element completely."""
    image = effective.get("mask-image")
    if image is None:
        return False
    if image.strip().lower() == "none":
        # `mask-image: none` does not mask the element at all.
        return False
    layers = split_css_top_level(image, keep_empty=True)
    if not layers:
        return False
    operators = effective.get("mask-composite", "add").strip().lower()
    if operators in CSS_WIDE_KEYWORDS:
        if operators != "initial":
            # The inherited value is not known here.
            return False
        # The initial value of the property is `add`.
        operators = "add"
    operators = split_css_top_level(operators, keep_empty=True)
    if not operators:
        operators = ["add"]
    if any(operator not in CSS_MASK_COMPOSITE_OPERATORS for operator in operators):
        return False
    images = []
    alphas = []
    layer_operators = []
    geometries = []
    for index, layer in enumerate(layers):
        if not layer:
            return False
        # The operator list is shorter than the layer list in some
        # declarations. The browser repeats the list in that case.
        layer_operators.append(operators[index % len(operators)])
        if layer == "none":
            # A layer without an image contributes a transparent black image
            # to the composite. It keeps its place and its operator.
            alphas.append(0.0)
            continue
        images.append(layer)
        # An unknown alpha stays unknown until the composite resolves it.
        alphas.append(css_mask_layer_alpha(layer))
        geometries.append(css_mask_layer_geometry(effective, index))
    if not images:
        # Without any image the declaration does not mask the element.
        return False
    if len(set(geometries)) > 1:
        # The layers cover different areas, so the composite depends on the
        # geometry of every layer. The verifier cannot resolve it.
        return False
    # The layers are listed from the topmost one to the bottommost one. Each
    # layer is composited onto the layers below it with its own operator.
    result = alphas[-1]
    for index in range(len(alphas) - 2, -1, -1):
        operator = layer_operators[index]
        if operator == "initial":
            operator = "add"
        result = css_mask_composite_alpha(
            operator, alphas[index], result
        )
        if result is None:
            return False
    return result is not None and result <= 0.0


def style_removes_box(style):
    """Return whether the style removes the element's box from the layout."""
    effective = effective_inline_style(style)
    if effective.get("display", "").strip().lower() == "none":
        return True
    if effective.get("content-visibility", "").strip().lower() == "hidden":
        return True
    return False


def style_suppresses_paint(style):
    """Return whether the style suppresses the element's own paint."""
    effective = effective_inline_style(style)
    if "opacity" in effective and css_opacity_is_fully_transparent(
        effective["opacity"]
    ):
        return True
    if "filter" in effective and filter_has_zero_opacity(effective["filter"]):
        return True
    if "clip-path" in effective and clip_path_fully_clips(effective["clip-path"]):
        return True
    return bool(style_mask_fully_clips(effective))


def style_hides_content_except_visibility(style):
    """Return whether the style keeps the element's content from being shown."""
    if style_removes_box(style) or style_suppresses_paint(style):
        return True
    effective = effective_inline_style(style)
    color = effective.get("color", "")
    text_fill = effective.get("-webkit-text-fill-color", "")
    return css_color_is_transparent(color) or css_color_is_transparent(text_fill)


def style_visibility_is_hidden(style):
    effective = effective_inline_style(style)
    return effective.get("visibility", "").strip().lower() in {"hidden", "collapse"}


def style_hides_content(style):
    return style_hides_content_except_visibility(style) or style_visibility_is_hidden(
        style
    )


def svg_length_is_zero(value):
    """Return whether an SVG length attribute is zero or missing."""
    if value is None:
        return True
    value = value.strip().lower()
    if value.endswith("%"):
        # A percentage depends on the viewport.
        return False
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(px)?", value)
    if not match:
        return True
    return float(match.group(1)) == 0.0


def html_first_attribute(tag_text, name):
    """Return (present, raw value) for the first matching HTML attribute."""
    if not tag_text:
        return False, None
    position = 1
    while position < len(tag_text) and tag_text[position].isspace():
        position += 1
    if position < len(tag_text) and tag_text[position] == "/":
        position += 1
    while position < len(tag_text) and not tag_text[position].isspace() and tag_text[position] not in ">/":
        position += 1
    found = False
    value = None
    while position < len(tag_text):
        while position < len(tag_text) and (tag_text[position].isspace() or tag_text[position] == "/"):
            position += 1
        if position >= len(tag_text) or tag_text[position] == ">":
            break
        name_start = position
        while (
            position < len(tag_text)
            and not tag_text[position].isspace()
            and tag_text[position] not in "=/>"
        ):
            position += 1
        attribute_name = tag_text[name_start:position].lower()
        while position < len(tag_text) and tag_text[position].isspace():
            position += 1
        attribute_value = None
        if position < len(tag_text) and tag_text[position] == "=":
            position += 1
            while position < len(tag_text) and tag_text[position].isspace():
                position += 1
            if position < len(tag_text) and tag_text[position] in "\"'":
                quote = tag_text[position]
                position += 1
                value_start = position
                while position < len(tag_text) and tag_text[position] != quote:
                    position += 1
                attribute_value = tag_text[value_start:position]
                if position < len(tag_text):
                    position += 1
            else:
                value_start = position
                while (
                    position < len(tag_text)
                    and not tag_text[position].isspace()
                    and tag_text[position] != ">"
                ):
                    position += 1
                attribute_value = tag_text[value_start:position]
        if attribute_name == name.lower() and not found:
            found = True
            value = attribute_value
    return found, value


def inline_style_creates_block_boundary(style):
    effective = effective_inline_style(style)
    display = effective.get("display", "").strip().lower()
    if not display:
        return False
    return display.split()[0] in {
        "block",
        "flow-root",
        "flex",
        "grid",
        "list-item",
        "table",
    }


class _ContactAnchorParser(HTMLParser):
    NON_RENDERED_TAGS = {
        "canvas",
        "datalist",
        "head",
        "iframe",
        "listing",
        "noembed",
        "noframes",
        "noscript",
        "optgroup",
        "option",
        "plaintext",
        "script",
        "select",
        "style",
        "template",
        "textarea",
        "title",
        "xmp",
    }
    # Elements that switch back to the HTML namespace. Inside them an `a`
    # element is a real HTMLAnchorElement and not a foreign element.
    MATHML_TEXT_INTEGRATION_POINTS = {"mi", "mo", "mn", "ms", "mtext"}
    SVG_HTML_INTEGRATION_POINTS = {"foreignobject", "desc", "title"}
    # MathML elements whose children are HTML elements.
    MATHML_HTML_INTEGRATION_ENCODINGS = {"application/xhtml+xml", "text/html"}
    # Foreign elements that are not painted by the browser.
    FOREIGN_NON_RENDERED_TAGS = {
        "math": {"annotation", "annotation-xml"},
        "svg": {"desc", "title"},
    }
    # Start tags that close an open `p` element.
    P_CLOSING_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "center",
        "details",
        "dialog",
        "dir",
        "div",
        "dl",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "hgroup",
        "hr",
        "listing",
        "main",
        "menu",
        "nav",
        "ol",
        "p",
        "plaintext",
        "pre",
        "search",
        "section",
        "summary",
        "table",
        "ul",
        "xmp",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    }
    HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
    # Elements that close an open `li`, `dd` or `dt` element.
    LIST_ITEM_TAGS = {"li"}
    DEFINITION_TAGS = {"dd", "dt"}
    # Elements that are implicitly closed when a table container starts.
    TABLE_ROW_TAGS = {"td", "th"}
    TABLE_SECTION_TAGS = {"tbody", "thead", "tfoot"}
    TABLE_RESET_TAGS = {"caption", "colgroup"}
    # Elements that stop the search for an element in scope.
    SCOPE_BOUNDARIES = {
        "applet",
        "caption",
        "html",
        "marquee",
        "object",
        "table",
        "td",
        "template",
        "th",
    }
    BUTTON_SCOPE_BOUNDARIES = SCOPE_BOUNDARIES | {"button"}
    LIST_ITEM_SCOPE_BOUNDARIES = SCOPE_BOUNDARIES | {"ol", "ul"}
    TABLE_SCOPE_BOUNDARIES = {"html", "table", "template"}
    # The search for an open definition item stops at these elements. A
    # nested definition list keeps the item of the outer list open.
    DEFINITION_SCOPE_BOUNDARIES = SCOPE_BOUNDARIES | {
        "blockquote",
        "body",
        "button",
        "center",
        "dir",
        "dl",
        "fieldset",
        "figure",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "listing",
        "main",
        "menu",
        "nav",
        "ol",
        "pre",
        "script",
        "section",
        "select",
        "summary",
        "tbody",
        "tfoot",
        "thead",
        "tr",
        "ul",
        "xmp",
    }
    # Elements that are closed by the implied end tag rules.
    IMPLIED_END_TAGS = {
        "dd",
        "dt",
        "li",
        "optgroup",
        "option",
        "p",
        "rb",
        "rp",
        "rt",
        "rtc",
    }
    # The user agent stylesheet gives links their own color. A rollback to the
    # lower origin restores that color instead of the inherited parent color.
    UA_LINK_COLOR = "-webkit-link"
    BLOCK_LEVEL_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "caption",
        "center",
        "dd",
        "details",
        "dialog",
        "dir",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hgroup",
        "hr",
        "html",
        "legend",
        "li",
        "main",
        "menu",
        "nav",
        "ol",
        "p",
        "pre",
        "search",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
    VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
    FOREIGN_SELF_CLOSING_ROOTS = {"math", "svg"}
    # Start tags that make the HTML parser leave the foreign content. The
    # parser pops the foreign elements and handles the token with the rules
    # of the HTML document.
    FOREIGN_BREAKOUT_TAGS = {
        "b",
        "big",
        "blockquote",
        "body",
        "br",
        "center",
        "code",
        "dd",
        "div",
        "dl",
        "dt",
        "em",
        "embed",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "hr",
        "i",
        "img",
        "li",
        "listing",
        "menu",
        "meta",
        "nobr",
        "ol",
        "p",
        "pre",
        "ruby",
        "s",
        "small",
        "span",
        "strong",
        "strike",
        "sub",
        "sup",
        "table",
        "tt",
        "u",
        "ul",
        "var",
    }

    def __init__(
        self,
        email,
        required_aria_labelledby=None,
        required_ancestor_tags=(),
        required_target_parent_tag=None,
        required_target_parent_id=None,
        capture_scope_text=False,
    ):
        super().__init__(convert_charrefs=True)
        self.email = email
        self.required_aria_labelledby = required_aria_labelledby
        self.required_ancestor_tags = tuple(required_ancestor_tags)
        self.required_target_parent_tag = required_target_parent_tag
        self.required_target_parent_id = required_target_parent_id
        self.capture_scope_text = capture_scope_text
        self.found = False
        self.scope_selected = False
        self.scope_text = []
        self._anchor = None
        self._contexts = []
        self._next_context_id = 0

    @staticmethod
    def _attribute(attrs, name):
        return next(
            (value for attribute, value in attrs if attribute.lower() == name),
            None,
        )

    @staticmethod
    def _has_attribute(attrs, name):
        return any(attribute.lower() == name for attribute, _ in attrs)

    @classmethod
    def _hides_content(cls, attrs, include_visibility=True):
        if any(attribute.lower() == "hidden" for attribute, _ in attrs):
            return True
        style = cls._attribute(attrs, "style") or ""
        if include_visibility:
            return style_hides_content(style)
        # A transparent text color only hides the glyphs it applies to. It is
        # evaluated per text run, so a descendant with its own visible color
        # stays detectable.
        return style_removes_box(style) or style_suppresses_paint(style)

    def _pop_context(self, tag):
        for index in range(len(self._contexts) - 1, -1, -1):
            if self._contexts[index]["tag"] == tag:
                popped = self._contexts[index:]
                del self._contexts[index:]
                self._finish_anchor_if_closed(popped)
                return popped
        return []

    def _finish_anchor_if_closed(self, popped):
        """Finish the active anchor when its own element was closed."""
        if not self._anchor:
            return
        if any(
            context["tag"] == "a" and context["namespace"] == "html"
            for context in popped
        ):
            self._finish_anchor()

    def _has_in_scope(self, tag, boundaries):
        """Return whether an element of that tag is open in the given scope."""
        for context in reversed(self._contexts):
            if context["tag"] == tag:
                return True
            if context["tag"] in boundaries:
                return False
        return False

    def _generate_implied_end_tags(self, excluded=()):
        """Close the elements that the implied end tag rules close."""
        while self._contexts:
            tag = self._contexts[-1]["tag"]
            if tag not in self.IMPLIED_END_TAGS or tag in excluded:
                return
            popped = self._contexts.pop()
            self._finish_anchor_if_closed([popped])

    def _pop_until(self, tags):
        """Close the open elements until one of the given tags was closed."""
        while self._contexts:
            popped = self._contexts.pop()
            self._finish_anchor_if_closed([popped])
            if popped["tag"] in tags:
                return

    def _has_table_in_scope(self):
        """Return whether a table element is open in table scope."""
        for context in reversed(self._contexts):
            if context["tag"] == "table":
                return True
            if context["tag"] in self.TABLE_SCOPE_BOUNDARIES:
                return False
        return False

    def _clear_stack_to_table_context(self):
        """Close the elements above the nearest table context.

        The HTML parser clears the stack back to a table context without
        closing the table element itself, so the table keeps its state.
        """
        for index in range(len(self._contexts) - 1, -1, -1):
            if self._contexts[index]["tag"] in {"table", "template", "html"}:
                popped = self._contexts[index + 1 :]
                del self._contexts[index + 1 :]
                self._finish_anchor_if_closed(popped)
                return

    def _find_definition_item(self):
        """Return the index of the open definition item, or None.

        The search for the previous item stops at a nested definition list
        and at the other special elements, so an inner item does not close
        the item of an outer list.
        """
        for index in range(len(self._contexts) - 1, -1, -1):
            tag = self._contexts[index]["tag"]
            if tag in self.DEFINITION_TAGS:
                return index
            if tag in self.DEFINITION_SCOPE_BOUNDARIES:
                return None
        return None

    def _close_p_element(self):
        """Close an open `p` element the way the HTML parser does."""
        if not self._has_in_scope("p", self.BUTTON_SCOPE_BOUNDARIES):
            return
        self._generate_implied_end_tags(excluded={"p"})
        self._pop_until({"p"})

    def _apply_implied_end_tags(self, tag):
        """Apply the implied end tag rules for a new start tag.

        Return whether the parser ignores the start tag completely.
        """
        if tag in self.P_CLOSING_TAGS:
            self._close_p_element()
        if tag in self.HEADING_TAGS:
            # A heading only closes the heading that is the current node.
            if self._contexts and self._contexts[-1]["tag"] in self.HEADING_TAGS:
                popped = self._contexts.pop()
                self._finish_anchor_if_closed([popped])
            return False
        if tag in self.LIST_ITEM_TAGS:
            if self._has_in_scope("li", self.LIST_ITEM_SCOPE_BOUNDARIES):
                self._generate_implied_end_tags(excluded={"li"})
                self._pop_until({"li"})
            # The parser closes an open paragraph before the item starts.
            self._close_p_element()
            return False
        if tag in self.DEFINITION_TAGS:
            index = self._find_definition_item()
            if index is not None:
                self._generate_implied_end_tags(excluded=self.DEFINITION_TAGS)
                popped = self._contexts[index:]
                del self._contexts[index:]
                self._finish_anchor_if_closed(popped)
            # The parser closes an open paragraph before the item starts.
            self._close_p_element()
            return False
        if tag in self.TABLE_ROW_TAGS:
            if self._has_in_scope("td", self.TABLE_SCOPE_BOUNDARIES) or self._has_in_scope(
                "th", self.TABLE_SCOPE_BOUNDARIES
            ):
                self._generate_implied_end_tags()
                self._pop_until(self.TABLE_ROW_TAGS)
            return False
        if tag == "tr":
            if self._has_in_scope("tr", self.TABLE_SCOPE_BOUNDARIES):
                self._generate_implied_end_tags()
                self._pop_until({"tr"})
            return False
        if tag in self.TABLE_SECTION_TAGS or tag in self.TABLE_RESET_TAGS:
            # A table section or reset tag clears the stack back to a table
            # context. The table element stays open, so it keeps its state.
            # Without a table in table scope the parser ignores the token.
            if not self._has_table_in_scope():
                return True
            self._clear_stack_to_table_context()
            return False
        if tag in {"option", "optgroup"}:
            # Inside a select only the current option is closed.
            if self._contexts and self._contexts[-1]["tag"] == "option":
                popped = self._contexts.pop()
                self._finish_anchor_if_closed([popped])
            if tag == "optgroup" and self._contexts and self._contexts[-1]["tag"] == "optgroup":
                popped = self._contexts.pop()
                self._finish_anchor_if_closed([popped])
            return False
        return False

    def _pop_foreign_contexts(self):
        """Leave the foreign content the way the HTML parser does.

        The parser pops the foreign elements until it reaches an
        integration point or an element of the HTML document. The token is
        then handled with the rules of the HTML document.
        """
        popped = []
        while self._contexts:
            context = self._contexts[-1]
            if context["namespace"] == "html":
                break
            if context.get("integration"):
                # An integration point already switches back to HTML.
                break
            popped.append(self._contexts.pop())
        if popped:
            self._finish_anchor_if_closed(popped)

    def _current_namespace(self):
        """Return the namespace of the current node."""
        if not self._contexts:
            return "html"
        return self._contexts[-1]["namespace"]

    def _resolve_namespace(self, tag):
        """Return the namespace that an element belongs to.

        The namespace follows the integration point of the parent element.
        A token inside foreign content keeps the namespace of its parent
        until it reaches an integration point, so an `svg` token inside a
        MathML element stays a MathML element.
        """
        parent = self._contexts[-1] if self._contexts else None
        parent_namespace = parent["namespace"] if parent else "html"
        parent_integration = parent.get("integration") if parent else None
        if parent_namespace == "html":
            # The token is handled like in the HTML document.
            if tag == "math":
                return "math"
            if tag == "svg":
                return "svg"
            return "html"
        if parent_integration == "mathml_text":
            if tag in {"mglyph", "malignmark"}:
                return "math"
            if tag == "svg":
                return "svg"
            if tag == "math":
                return "math"
            return "html"
        if parent_integration == "html":
            if tag == "svg":
                return "svg"
            if tag == "math":
                return "math"
            return "html"
        # The parent is foreign content without an integration point, so the
        # token keeps the namespace of its parent.
        return parent_namespace

    def _integration_point(self, tag, namespace, attrs):
        """Return the integration point status of an element."""
        if namespace == "math":
            if tag in self.MATHML_TEXT_INTEGRATION_POINTS:
                return "mathml_text"
            if tag == "annotation-xml":
                encoding = (self._attribute(attrs, "encoding") or "").strip().lower()
                if encoding in self.MATHML_HTML_INTEGRATION_ENCODINGS:
                    return "html"
            return None
        if namespace == "svg" and tag in self.SVG_HTML_INTEGRATION_POINTS:
            return "html"
        return None

    def _visibility_is_hidden(self, visibility_visible=False):
        hidden = False
        for context in self._contexts:
            if context["visibility_visible"]:
                hidden = False
            elif context["visibility_hidden"]:
                hidden = True
        if visibility_visible:
            hidden = False
        return hidden

    def _is_hidden_context(
        self,
        summary_details_id=None,
        visibility_visible=False,
        include_visibility=True,
    ):
        if any(
            context["hidden"] or context["nonrendered"]
            for context in self._contexts
        ):
            return True
        if include_visibility and self._visibility_is_hidden(visibility_visible):
            return True
        for index, context in enumerate(self._contexts):
            if not context["closed_details"]:
                continue
            if context["id"] == summary_details_id:
                continue
            if any(
                later["summary_details_id"] == context["id"]
                for later in self._contexts[index + 1 :]
            ):
                continue
            return True
        return False

    def _is_in_scope(self):
        if self.required_aria_labelledby is not None and not any(
            context["target"] for context in self._contexts
        ):
            return False
        return all(
            any(context["tag"] == tag for context in self._contexts)
            for tag in self.required_ancestor_tags
        )

    def _is_layout_break(self, attrs, style):
        """Return whether a <br> still breaks the line in the rendered layout."""
        if self._has_attribute(attrs, "hidden"):
            return False
        effective = effective_inline_style(style)
        if effective.get("display", "").strip().lower() == "none":
            return False
        return not any(
            context["layout_hidden"] or context["nonrendered"]
            for context in self._contexts
        )

    @staticmethod
    def _resolve_inherited_text_color(
        value, inherited, tag=None, user_agent_link=False
    ):
        """Resolve an inherited `color` declaration against its parent."""
        if value is None:
            if user_agent_link:
                # The user agent stylesheet gives a link its own colour, so a
                # link without an author colour does not inherit the colour of
                # its parent.
                return _ContactAnchorParser.UA_LINK_COLOR
            return inherited
        keyword = value.strip().lower()
        if keyword in {"inherit", "unset"}:
            return inherited
        if keyword == "currentcolor":
            # `color: currentColor` computes to the inherited color.
            return inherited
        if keyword in {"revert", "revert-layer"}:
            # A rollback undoes the element declaration. The user agent
            # stylesheet gives links their own color, so a link restores that
            # lower-origin color instead of the inherited parent color.
            if user_agent_link:
                return _ContactAnchorParser.UA_LINK_COLOR
            # Without a lower-origin color the inherited value applies again.
            return inherited
        if keyword == "initial":
            return None
        return value

    @staticmethod
    def _resolve_inherited_text_fill(value, inherited):
        """Resolve a `-webkit-text-fill-color` declaration."""
        if value is None:
            return inherited
        keyword = value.strip().lower()
        if keyword in {"inherit", "unset"}:
            return inherited
        if keyword == "currentcolor":
            # `currentColor` is inherited as a keyword. It resolves against
            # the color of the element that carries the text.
            return "currentcolor"
        if keyword in {"revert", "revert-layer"}:
            # A rollback undoes the element declaration. The user agent
            # stylesheet has no text fill rule, so the inherited value
            # applies again.
            return inherited
        if keyword == "initial":
            return None
        return value

    def _effective_text_colors(self):
        """Return the inherited text colors that apply to the current text."""
        color = None
        text_fill = None
        for context in self._contexts:
            color = self._resolve_inherited_text_color(
                context["color"],
                color,
                context["tag"],
                context.get("user_agent_link", False),
            )
            text_fill = self._resolve_inherited_text_fill(
                context["text_fill"], text_fill
            )
        return color, text_fill

    def _finish_anchor(self):
        if not self._anchor:
            return
        visible_text = re.sub(
            r"[ \t\n\f\r]+", " ", "".join(self._anchor["text"])
        ).strip(" \t\n\f\r")
        if (
            self._anchor["renderable"]
            and self._anchor["in_scope"]
            and self._anchor["href"] == f"mailto:{self.email}"
            and visible_text == self.email
        ):
            self.found = True
        self._anchor = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        parent = self._contexts[-1] if self._contexts else None
        if (
            parent is not None
            and parent["namespace"] != "html"
            and not parent.get("integration")
            and tag in self.FOREIGN_BREAKOUT_TAGS
        ):
            # The HTML parser leaves the foreign content at these tags and
            # handles the token with the rules of the HTML document.
            self._pop_foreign_contexts()
        # The HTML parser closes elements implicitly when a new start tag
        # arrives. The restructuring must not keep the hidden state of a
        # closed element, so the link after an implied end stays visible.
        # The rules apply in the HTML namespace only: inside foreign content
        # the elements stay open.
        if self._current_namespace() == "html":
            if self._apply_implied_end_tags(tag):
                # The parser ignores a table section tag without a table in
                # table scope.
                return
        namespace = self._resolve_namespace(tag)
        # An `a` element in a foreign namespace is not an HTML anchor. It
        # cannot carry the contact link of the rendered document and it does
        # not close the anchor of the HTML document.
        foreign_anchor = tag == "a" and namespace != "html"
        if tag == "a" and not foreign_anchor:
            # Browsers implicitly close an active anchor when another starts.
            self._finish_anchor()
            self._pop_context("a")

        style = self._attribute(attrs, "style") or ""
        hidden_attribute = self._has_attribute(attrs, "hidden")
        hidden = self._hides_content(attrs, include_visibility=False)
        has_popover = self._has_attribute(attrs, "popover")
        has_open = self._has_attribute(attrs, "open")
        # The user agent stylesheet keeps an open dialog visible even when it
        # carries the popover attribute.
        open_dialog = tag == "dialog" and has_open
        if tag == "dialog" and not open_dialog:
            hidden = True
        effective_style = effective_inline_style(style)
        display = effective_style.get("display", "").strip().lower()
        # The user agent stylesheet keeps a popover that is not shown at
        # display:none. An author declaration of `display` overrides that
        # rule, so the popover is then painted and laid out. A rollback to
        # the user agent stylesheet restores the `display:none`.
        display_rolls_back = display in {"revert", "revert-layer"}
        popover_hidden = (
            has_popover
            and not open_dialog
            and ("display" not in effective_style or display_rolls_back)
        )
        if popover_hidden:
            hidden = True
        parent_context = self._contexts[-1] if self._contexts else None
        nonrendered = tag in self.NON_RENDERED_TAGS
        if (
            namespace in self.FOREIGN_NON_RENDERED_TAGS
            and tag in self.FOREIGN_NON_RENDERED_TAGS[namespace]
        ):
            # Some foreign elements, for example `svg desc`, are not painted.
            nonrendered = True
        if namespace == "svg" and tag == "foreignobject":
            # A foreign object without a size does not paint its children.
            if svg_length_is_zero(self._attribute(attrs, "width")) or (
                svg_length_is_zero(self._attribute(attrs, "height"))
            ):
                nonrendered = True

        effective_visibility = effective_style.get("visibility", "").strip().lower()
        visibility_hidden = effective_visibility in {"hidden", "collapse"}
        visibility_visible = effective_visibility == "visible"
        # A popover that is not shown is display:none, so it removes its
        # descendants from the layout as well. Paint suppression alone (for
        # example opacity:0) keeps the box and therefore its line breaks.
        layout_hidden = (
            hidden_attribute
            or popover_hidden
            or style_removes_box(style)
        )
        closed_details = tag == "details" and not self._has_attribute(
            attrs, "open"
        )
        summary_details_id = None
        if (
            tag == "summary"
            and parent_context is not None
            and parent_context["tag"] == "details"
            and parent_context["closed_details"]
            and not parent_context["summary_slot_used"]
        ):
            summary_details_id = parent_context["id"]
            parent_context["summary_slot_used"] = True

        hard_renderable = not (
            self._is_hidden_context(
                summary_details_id=summary_details_id,
                include_visibility=False,
            )
            or hidden
            or nonrendered
        )
        renderable = hard_renderable and not visibility_hidden
        block_boundary = (
            tag in self.BLOCK_LEVEL_TAGS
            or inline_style_creates_block_boundary(style)
        )
        target = False
        if (
            self.required_aria_labelledby is not None
            and tag == "section"
            and not self.scope_selected
        ):
            labelled_by = self._attribute(attrs, "aria-labelledby") or ""
            target = self.required_aria_labelledby in labelled_by.split()
            if target:
                target = all(
                    any(context["tag"] == required for context in self._contexts)
                    for required in self.required_ancestor_tags
                )
            if target and self.required_target_parent_tag is not None:
                target = (
                    parent_context is not None
                    and parent_context["tag"] == self.required_target_parent_tag
                )
            if target and self.required_target_parent_id is not None:
                target = (
                    parent_context is not None
                    and parent_context.get("element_id")
                    == self.required_target_parent_id
                )
            if target and any(
                context["tag"] in {"template", "noscript"}
                for context in self._contexts
            ):
                # Template and noscript contents are inert and are not part of
                # the live document. A copy of the Impressum section in one of
                # them must not select the scope of the rendered footer.
                target = False
            self.scope_selected = target

        raw_tag = self.get_starttag_text() or ""
        has_href, raw_href = html_first_attribute(raw_tag, "href")
        if tag == "a" and hard_renderable and not foreign_anchor:
            self._anchor = {
                "href": raw_href if has_href else None,
                "text": [],
                "renderable": True,
                "in_scope": self._is_in_scope(),
            }
        elif tag == "br" and self._anchor and self._is_layout_break(attrs, style):
            # A line break belongs to the layout, not to the painted glyphs.
            # An invisible break still separates the rendered label text.
            self._anchor["text"].append("\n")
        elif (
            tag != "a"
            and self._anchor
            and renderable
            and block_boundary
        ):
            self._anchor["text"].append("\n")
        if tag not in self.VOID_TAGS:
            context_id = self._next_context_id
            self._next_context_id += 1
            self._contexts.append(
                {
                    "id": context_id,
                    "tag": tag,
                    "namespace": namespace,
                    "integration": self._integration_point(tag, namespace, attrs),
                    "element_id": self._attribute(attrs, "id"),
                    "hidden": hidden,
                    "nonrendered": nonrendered,
                    "target": target,
                    "visible_block": renderable and block_boundary,
                    "visibility_hidden": visibility_hidden,
                    "visibility_visible": visibility_visible,
                    "closed_details": closed_details,
                    "summary_details_id": summary_details_id,
                    "summary_slot_used": False,
                    "layout_hidden": layout_hidden,
                    "color": effective_style.get("color"),
                    "text_fill": effective_style.get("-webkit-text-fill-color"),
                    # Only a link with an `href` matches the user agent rule
                    # that gives links their own color.
                    "user_agent_link": (
                        tag == "a" and has_href and namespace == "html"
                    ),
                }
            )

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self._current_namespace() != "html":
            # In foreign content every element honors the self-closing slash.
            self.handle_starttag(tag, attrs)
            self._pop_context(tag)
            return
        if tag in self.FOREIGN_SELF_CLOSING_ROOTS:
            # A foreign-content root honors the self-closing slash: the
            # element is created and closed at once.
            return
        # HTML ignores the self-closing slash on non-void elements. Keeping the
        # element open also keeps script/style/template contents inert.
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self._is_hidden_context():
            return
        color, text_fill = self._effective_text_colors()
        if text_fill is not None and text_fill.strip().lower() == "currentcolor":
            # `currentColor` resolves against the color of the text element.
            text_fill = color
        # The text fill color paints the glyphs and overrides `color`.
        effective_fill = text_fill if text_fill is not None else color
        if css_color_is_transparent(effective_fill):
            # The glyphs are not painted, so the text is not visible. A
            # descendant with its own visible color is evaluated on its own.
            return
        if (
            self.capture_scope_text
            and any(context["target"] for context in self._contexts)
        ):
            self.scope_text.append(data)
        if self._anchor:
            self._anchor["text"].append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        # A foreign anchor does not end the anchor of the HTML document.
        popped = self._pop_context(tag)
        if self._anchor and popped and popped[0]["visible_block"]:
            self._anchor["text"].append("\n")

    def close(self):
        super().close()
        self._finish_anchor()


def has_html_contact_link(
    fragment,
    email,
    required_aria_labelledby=None,
    required_ancestor_tags=(),
):
    parser = _ContactAnchorParser(
        email,
        required_aria_labelledby=required_aria_labelledby,
        required_ancestor_tags=required_ancestor_tags,
    )
    try:
        parser.feed(fragment)
        parser.close()
    except (AssertionError, ValueError):
        return False
    return parser.found


def parse_impressum_html(source, email, label):
    """Parse the rendered footer section and its visible contact anchor."""
    parser = _ContactAnchorParser(
        email,
        required_aria_labelledby=label,
        required_ancestor_tags=("footer",),
        required_target_parent_tag="footer",
        required_target_parent_id="foot",
        capture_scope_text=True,
    )
    try:
        parser.feed(source)
        parser.close()
    except (AssertionError, ValueError):
        return None
    return parser


def markdown_inline_block_end(source, start):
    # Delimiter state is local to one Markdown leaf block. It must not leak
    # across blank lines, new list items, blockquote containers, or headings.
    opener_line_start = source.rfind("\n", 0, start) + 1
    opener_line_end = source.find("\n", start)
    if opener_line_end < 0:
        opener_line_end = len(source)
    opener = parse_markdown_container(
        source[opener_line_start:opener_line_end]
    )
    opener_quote_depth = opener["blockquote_depth"]

    boundary = re.search(r"\r?\n[ \t]*\r?\n", source[start:])
    block_end = len(source) if boundary is None else start + boundary.start()

    line_start = opener_line_end + 1
    while line_start < block_end:
        line_end = source.find("\n", line_start)
        if line_end < 0 or line_end > block_end:
            line_end = block_end
        parsed = parse_markdown_container(source[line_start:line_end])
        quote_depth = parsed["blockquote_depth"]

        if parsed["list_markers"]:
            # A list marker starts a different leaf container.
            return line_start
        if quote_depth and quote_depth != opener_quote_depth:
            # A blockquote marker at a different depth starts a different
            # container. A missing marker may be a lazy paragraph continuation.
            return line_start
        if markdown_is_block_boundary_line(parsed["content"]):
            return line_start

        line_start = line_end + 1

    return block_end


def markdown_code_span_ranges(source):
    ranges = []
    index = 0
    while index < len(source):
        if source[index] != "`":
            index += 1
            continue

        backslashes = 0
        cursor = index - 1
        while cursor >= 0 and source[cursor] == "\\":
            backslashes += 1
            cursor -= 1
        if backslashes % 2:
            # An odd backslash run escapes this backtick.
            index += 1
            continue

        opener_start = index
        while index < len(source) and source[index] == "`":
            index += 1
        opener_end = index
        opener_length = opener_end - opener_start
        block_end = markdown_inline_block_end(source, opener_start)
        cursor = opener_end
        while cursor < block_end:
            if source[cursor] != "`":
                cursor += 1
                continue
            closer_start = cursor
            while cursor < block_end and source[cursor] == "`":
                cursor += 1
            closer_length = cursor - closer_start
            if closer_length == opener_length:
                ranges.append(
                    (opener_start, cursor, source[opener_end:closer_start])
                )
                index = cursor
                break
        else:
            index = opener_end
    return ranges


def mask_markdown_code_spans(source, ranges):
    masked = list(source)
    for start, end, _ in ranges:
        for index in range(start, end):
            if masked[index] not in "\r\n":
                masked[index] = " "
    return "".join(masked)


def markdown_comment_openers(source, ignored_ranges=()):
    """Return unescaped HTML-comment openers outside ignored ranges."""
    openers = []
    for match in re.finditer(r"<!--", source):
        position = match.start()
        if markdown_is_escaped(source, position):
            continue
        if any(
            range_start <= position < range_end
            for range_start, range_end, _ in ignored_ranges
        ):
            continue
        openers.append(position)
    return openers


def markdown_comment_close(source, start):
    # Once an opener outside code has been recognized, comment content is raw
    # HTML: the first following terminator closes it even when backticks would
    # otherwise make the terminator look like part of a code span.
    return source.find("-->", start + 4)


def mask_html_comments(source, replacement=" ", ignored_ranges=()):
    masked = list(source)
    for start in markdown_comment_openers(source, ignored_ranges):
        close = markdown_comment_close(source, start)
        end = len(source) if close < 0 else close + 3
        for position in range(start, end):
            if masked[position] not in "\r\n":
                masked[position] = replacement
    return "".join(masked)


def markdown_closing_bracket(source, start):
    depth = 0
    index = start
    block_end = markdown_inline_block_end(source, start)
    while index < block_end:
        character = source[index]
        if character == "\\" and index + 1 < block_end:
            index += 2
            continue
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def markdown_closing_parenthesis(source, start):
    depth = 0
    quote = None
    angle = False
    index = start
    block_end = markdown_inline_block_end(source, start)
    while index < block_end:
        character = source[index]
        if character == "\\" and index + 1 < block_end:
            index += 2
            continue
        if quote:
            if character == quote:
                quote = None
        elif character in "\"'":
            quote = character
        elif character == "<" and depth == 0:
            angle = True
        elif character == ">" and angle:
            angle = False
        elif not angle:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    return index + 1
        index += 1
    return None


def markdown_unclosed_comment_start(source, ignored_ranges=()):
    for start in markdown_comment_openers(source, ignored_ranges):
        close = markdown_comment_close(source, start)
        if close < 0:
            return start
    return None


def mask_markdown_line(source):
    return "".join(
        character if character in "\r\n" else " " for character in source
    )


def markdown_has_comment_outside_code(source, code_ranges):
    return bool(markdown_comment_openers(source, code_ranges))


def markdown_is_escaped(source, index):
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and source[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def markdown_title_end(source, start, end=None):
    if end is None:
        end = len(source)
    opener = source[start]
    closer = opener if opener in "\"'" else ")"
    cursor = start + 1
    while cursor < end:
        character = source[cursor]
        if character == "\\" and cursor + 1 < end:
            cursor += 2
            continue
        if character == closer:
            return cursor
        if opener == "(" and character == "(":
            return None
        cursor += 1
    return None


def parse_markdown_inline_link(source, closing_bracket):
    block_end = markdown_inline_block_end(source, closing_bracket)
    if (
        closing_bracket + 1 >= block_end
        or source[closing_bracket + 1] != "("
    ):
        return None

    cursor = closing_bracket + 2
    while cursor < block_end and source[cursor] in " \t\r\n":
        cursor += 1
    if cursor >= block_end:
        return None

    angle_destination = source[cursor] == "<"
    if angle_destination:
        destination_start = cursor + 1
        cursor = source.find(">", destination_start, block_end)
        if cursor < 0 or "\n" in source[destination_start:cursor]:
            return None
        destination = source[destination_start:cursor]
        cursor += 1
    else:
        destination_start = cursor
        while (
            cursor < block_end
            and source[cursor] not in " \t\r\n)"
        ):
            cursor += 1
        if cursor == destination_start:
            return None
        destination = source[destination_start:cursor]
    destination_end = cursor

    after_destination = cursor
    while cursor < block_end and source[cursor] in " \t\r\n":
        cursor += 1
    had_whitespace = cursor > after_destination

    has_title = False
    protected_end = destination_end
    if cursor < block_end and source[cursor] in "\"'(":
        if not had_whitespace:
            return None
        title_end = markdown_title_end(source, cursor, block_end)
        if title_end is None:
            return None
        cursor = title_end + 1
        has_title = True
        protected_end = cursor
        while cursor < block_end and source[cursor] in " \t\r\n":
            cursor += 1

    if cursor >= block_end or source[cursor] != ")":
        return None
    return {
        "destination": destination,
        "end": cursor + 1,
        "angle_destination": angle_destination,
        "has_title": has_title,
        # The destination and the title are not raw HTML.
        "protected_start": destination_start,
        "protected_end": protected_end,
    }


def markdown_label_contains_inline_link(source, start, end):
    index = start + 1
    while index < end:
        if source[index] != "[" or markdown_is_escaped(source, index):
            index += 1
            continue
        closing_bracket = markdown_closing_bracket(source, index)
        if closing_bracket is None or closing_bracket >= end:
            index += 1
            continue
        if parse_markdown_inline_link(source, closing_bracket) is not None:
            return True
        index = closing_bracket + 1
    return False


def markdown_link_token_ranges(source):
    """Return the ranges of the link destinations and titles.

    A destination or a title is not raw HTML, so a tag inside one does not
    open an HTML element.
    """
    ranges = []
    index = 0
    while index < len(source):
        if source[index] != "[" or markdown_is_escaped(source, index):
            index += 1
            continue
        closing_bracket = markdown_closing_bracket(source, index)
        if closing_bracket is None:
            index += 1
            continue
        link = parse_markdown_inline_link(source, closing_bracket)
        if link is None:
            index = closing_bracket + 1
            continue
        ranges.append((link["protected_start"], link["protected_end"]))
        index = link["end"]
    return ranges


def markdown_inline_html_ranges(source):
    """Return source ranges that are covered by a raw HTML element.

    A raw HTML block is removed from the Markdown source before this runs, so
    only the inline HTML elements remain here. A link inside one of them is
    part of the raw markup and not a top-level Markdown link.
    """
    code_ranges = markdown_code_span_ranges(source)
    link_ranges = markdown_link_token_ranges(source)
    void_tags = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
    stack = []
    ranges = []
    index = 0
    while index < len(source):
        start = source.find("<", index)
        if start < 0:
            break
        if markdown_is_escaped(source, start):
            # An escaped opening angle bracket is literal Markdown text.
            index = start + 1
            continue
        if any(
            range_start <= start < range_end
            for range_start, range_end, _ in code_ranges
        ):
            # HTML-looking text inside a code span is literal text.
            index = start + 1
            continue
        if any(
            range_start <= start < range_end
            for range_start, range_end in link_ranges
        ):
            # HTML-looking text inside a link destination or title is not
            # raw HTML.
            index = start + 1
            continue
        end = html_tag_end(source, start)
        if end is None:
            index = start + 1
            continue
        tag = source[start:end]
        name_match = re.match(r"<\s*/?\s*([A-Za-z][A-Za-z0-9-]*)", tag)
        if not name_match:
            index = end
            continue
        name = name_match.group(1).lower()
        if tag.lstrip().startswith("</"):
            for stack_index in range(len(stack) - 1, -1, -1):
                if stack[stack_index]["tag"] != name:
                    continue
                closed = stack[stack_index:]
                del stack[stack_index:]
                # The innermost element ends at the closing tag, the outer
                # elements end where the inner one ended.
                end_position = start
                for frame in reversed(closed):
                    ranges.append((frame["start"], end_position))
                    end_position = frame["start"]
                break
        else:
            foreign = name in {"svg", "math"} or (
                bool(stack) and stack[-1]["foreign"]
            )
            # The HTML parser ignores the self-closing slash on a non-void
            # element, so the element stays open. An element in foreign
            # content honors the slash.
            self_closing = name in void_tags or foreign
            if not self_closing:
                stack.append(
                    {"tag": name, "start": end, "foreign": foreign}
                )
        index = end
    for frame in stack:
        # An element that is never closed reaches the end of the source.
        ranges.append((frame["start"], len(source)))
    return sorted(ranges)


def markdown_inline_links(source, masked=None):
    if masked is None:
        masked = source
    links = []
    index = 0
    while index < len(masked):
        if masked[index] != "[" or markdown_is_escaped(masked, index):
            index += 1
            continue
        closing_bracket = markdown_closing_bracket(masked, index)
        if closing_bracket is None:
            index += 1
            continue
        if markdown_label_contains_inline_link(masked, index, closing_bracket):
            # The supported contract is deliberately limited to top-level
            # inline links. A complete outer link construct hides any nested
            # source link from this verifier.
            outer_link = parse_markdown_inline_link(source, closing_bracket)
            if outer_link is not None:
                index = outer_link["end"]
            else:
                index = closing_bracket + 1
            continue
        link = parse_markdown_inline_link(source, closing_bracket)
        if link is None:
            index += 1
            continue
        links.append(
            {
                "label_start": index + 1,
                "label_end": closing_bracket,
                "destination": link["destination"],
                "angle_destination": link["angle_destination"],
                "has_title": link["has_title"],
            }
        )
        # Skip the complete construct so text in another link's label,
        # destination, or title cannot be mistaken for a separate anchor.
        index = link["end"]
    return links


def mask_markdown_image_descriptions(source):
    masked = list(source)
    index = 0
    while index < len(source) - 1:
        if source[index] != "!" or source[index + 1] != "[":
            index += 1
            continue
        backslashes = 0
        cursor = index - 1
        while cursor >= 0 and source[cursor] == "\\":
            backslashes += 1
            cursor -= 1
        if backslashes % 2:
            index += 1
            continue
        closing_bracket = markdown_closing_bracket(source, index + 1)
        if closing_bracket is None:
            # An unmatched image opener is literal text. It must not mask a
            # later paragraph.
            index += 1
            continue
        destination = closing_bracket + 1
        while destination < len(source) and source[destination] in " \t":
            destination += 1
        if destination < len(source) and source[destination] == "(":
            close = markdown_closing_parenthesis(source, destination)
            if close is None:
                index += 1
                continue
            end = close
        elif destination < len(source) and source[destination] == "[":
            reference_end = markdown_closing_bracket(source, destination)
            if reference_end is None:
                index += 1
                continue
            end = reference_end + 1
        else:
            index += 1
            continue
        for position in range(index + 1, end):
            if masked[position] not in "\r\n":
                masked[position] = " "
        index = end
    return "".join(masked)


def mask_html_tags(source):
    masked = list(source)
    index = 0
    while index < len(source):
        if source[index] != "<":
            index += 1
            continue
        name_start = index + 1
        if name_start < len(source) and source[name_start] == "/":
            name_start += 1
        name_end = name_start
        while name_end < len(source) and (
            source[name_end].isalnum() or source[name_end] == "-"
        ):
            name_end += 1
        if (
            name_end == name_start
            or name_end >= len(source)
            or source[name_end] not in " \t\r\n/>"
        ):
            index += 1
            continue
        quote = None
        cursor = name_end
        while cursor < len(source):
            character = source[cursor]
            if quote:
                if character == quote:
                    quote = None
            elif character in "\"'":
                quote = character
            elif character == ">":
                for position in range(index, cursor + 1):
                    if masked[position] not in "\r\n":
                        masked[position] = " "
                index = cursor + 1
                break
            cursor += 1
        else:
            index += 1
    return "".join(masked)


def render_markdown_code_span(content):
    rendered = re.sub(r"\r\n|\r|\n", " ", content)
    if rendered.startswith(" ") and rendered.endswith(" ") and rendered.strip(" "):
        rendered = rendered[1:-1]
    return rendered


def parse_markdown_container(line):
    expanded = line.expandtabs(4)
    position = 0
    blockquote_depth = 0
    list_markers = []
    list_marker_positions = []
    container_marker_positions = []
    list_indent = 0
    list_base = 0
    while position < len(expanded):
        blockquote = re.match(r"[ ]{0,3}>[ ]?", expanded[position:])
        if blockquote:
            marker_offset = blockquote.group(0).index(">")
            container_marker_positions.append(position + marker_offset)
            position += blockquote.end()
            blockquote_depth += 1
            list_base = position
            list_markers = []
            list_marker_positions = []
            list_indent = 0
            continue
        list_item = re.match(
            r"[ ]{0,3}([-+*]|\d{1,9}[.)])([ ]+)",
            expanded[position:],
        )
        if list_item:
            marker = list_item.group(1)
            spaces = list_item.group(2)
            consumed_spaces = len(spaces) if len(spaces) <= 4 else 1
            marker_offset = list_item.start(1)
            marker_position = position + marker_offset
            list_marker_positions.append(marker_position)
            container_marker_positions.append(marker_position)
            position += marker_offset + len(marker) + consumed_spaces
            list_markers.append(marker)
            list_indent = position - list_base
            continue
        break
    content = expanded[position:]
    leading = len(content) - len(content.lstrip(" "))
    return {
        "blockquote_depth": blockquote_depth,
        "list_markers": list_markers,
        "list_marker_positions": list_marker_positions,
        "container_marker_positions": container_marker_positions,
        "list_indent": list_indent,
        "list_base": list_base,
        "leaf_column": position + leading,
        "content": content,
    }


def markdown_is_table_delimiter_row(content):
    stripped = content.strip()
    if "|" not in stripped:
        return False
    cells = stripped.strip("|").split("|")
    return bool(cells) and all(
        re.fullmatch(r":?-+:?", cell.strip()) for cell in cells
    )


def markdown_is_block_boundary_line(content):
    stripped = content
    if re.match(r"^[ ]{0,3}#{1,6}(?:[ \t]+|$)", stripped):
        return True
    if re.match(
        r"^[ ]{0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|"
        r"(?:_[ \t]*){3,})$",
        stripped,
    ):
        return True
    # Setext heading underlines end the preceding paragraph as a block. A
    # single or double hyphen is a valid setext underline; three or more
    # hyphens can also be a thematic break, which has the same block boundary.
    return bool(
        re.match(r"^[ ]{0,3}(?:=+|-+)[ \t]*$", stripped)
    )


def mask_markdown_definition_blocks(source):
    footnote_definition = re.compile(
        r"^[ ]{0,3}\[\^(?:\\.|[^\]\\])+\]:"
    )
    reference_definition = re.compile(
        r"^[ ]{0,3}\[(?!\^)(?:\\.|[^\]\\])+\]:"
    )

    def title_closer(text, opener):
        closer = opener if opener in "\"'" else ")"
        cursor = 1
        while cursor < len(text):
            if text[cursor] == "\\":
                cursor += 2
                continue
            if text[cursor] == closer:
                return cursor
            cursor += 1
        return None

    def split_destination_and_title(rest):
        stripped = rest.strip()
        if not stripped:
            return None
        if stripped.startswith("<"):
            end = stripped.find(">")
            if end < 0:
                return None
            destination = stripped[1:end]
            remainder = stripped[end + 1 :]
        else:
            match = re.match(r"(\S+)(.*)$", stripped, re.DOTALL)
            if not match:
                return None
            destination = match.group(1)
            remainder = match.group(2)
        return destination, remainder.lstrip()

    lines = []
    state = None
    for line in source.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body) :]
        parsed = parse_markdown_container(body)
        content = parsed["content"]
        stripped = content.strip()

        if state:
            kind = state["kind"]
            if kind == "footnote":
                if not stripped:
                    state = None
                    lines.append(line)
                else:
                    lines.append(" " * len(body) + ending)
                continue
            if kind == "destination":
                if not stripped:
                    state = None
                    lines.append(line)
                    continue
                if stripped.startswith(("\"", "'", "(")):
                    state = None
                else:
                    parts = split_destination_and_title(stripped)
                    is_inline_link = bool(
                        re.fullmatch(r"\[[^\]]*\]\([^\n]*\)", stripped)
                    )
                    if parts is None or is_inline_link:
                        state = None
                    else:
                        lines.append(" " * len(body) + ending)
                        remainder = parts[1]
                        if remainder and remainder[0] in "\"'(":
                            closer = title_closer(remainder, remainder[0])
                            if closer is None:
                                state = {
                                    "kind": "title_continuation",
                                    "opener": remainder[0],
                                }
                            else:
                                state = None
                        else:
                            state = {"kind": "title"}
                        continue
            elif kind == "title":
                if not stripped:
                    state = None
                    lines.append(line)
                    continue
                if stripped[0] in "\"'(":
                    lines.append(" " * len(body) + ending)
                    closer = title_closer(stripped, stripped[0])
                    if closer is None:
                        state = {
                            "kind": "title_continuation",
                            "opener": stripped[0],
                        }
                    continue
                state = None
            elif kind == "title_continuation":
                lines.append(" " * len(body) + ending)
                closer = title_closer(stripped, state["opener"])
                if closer is not None:
                    state = None
                continue

        footnote_match = footnote_definition.match(content)
        reference_match = reference_definition.match(content)
        if footnote_match:
            lines.append(" " * len(body) + ending)
            state = {"kind": "footnote"}
            continue
        if reference_match:
            lines.append(" " * len(body) + ending)
            rest = content[reference_match.end() :]
            parts = split_destination_and_title(rest)
            if parts is None:
                state = {"kind": "destination"}
            else:
                remainder = parts[1]
                if remainder and remainder[0] in "\"'(":
                    closer = title_closer(remainder, remainder[0])
                    if closer is None:
                        state = {
                            "kind": "title_continuation",
                            "opener": remainder[0],
                        }
                else:
                    state = {"kind": "title"}
            continue

        lines.append(line)

    return "".join(lines)


def markdown_fence_candidate(line, expected=None):
    parsed = parse_markdown_container(line)
    content = parsed["content"]
    if expected:
        if parsed["blockquote_depth"] != expected["blockquote_depth"]:
            return None
        if expected["list_markers"]:
            if parsed["list_markers"]:
                # Repeating a list marker starts another item; it does not close
                # a fence opened in the previous item.
                return None
            leading = len(content) - len(content.lstrip(" "))
            if leading < expected["list_indent"]:
                return None
            content = content[expected["list_indent"] :]
        elif parsed["list_markers"]:
            return None
    marker = re.match(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$", content)
    if not marker:
        return None
    return parsed, marker.group(1), marker.group(2)


def markdown_container_exits(parsed, container):
    """Return whether a line leaves the Markdown container that was opened."""
    exits = parsed["blockquote_depth"] < container["blockquote_depth"]
    if container["list_markers"] or container.get("list_indent"):
        list_base = container.get("list_base", 0)
        list_boundary = list_base + container["list_indent"]
        marker_positions = parsed.get("container_marker_positions", [])
        relevant_markers = [
            position for position in marker_positions if position >= list_base
        ]
        if relevant_markers:
            # A new container at a column before the list item's content
            # boundary leaves that item. Markers at or after the boundary are
            # nested containers and remain inside it.
            exits = exits or min(relevant_markers) < list_boundary
        elif parsed["content"].strip():
            exits = exits or parsed.get("leaf_column", 0) < list_boundary
    return exits


def markdown_container_context(
    parsed,
    content,
    active_list_indent=None,
    active_list_base=0,
):
    """Describe the Markdown container of a line for later exit checks.

    A continuation line without its own list marker still belongs to the
    active list item, so the item boundary is kept for raw HTML blocks.
    """
    list_markers = parsed["list_markers"]
    list_indent = parsed["list_indent"]
    list_base = parsed["list_base"]
    if not list_markers and active_list_indent:
        leading = len(content) - len(content.lstrip(" "))
        if leading >= active_list_indent:
            list_indent = active_list_indent
            list_base = active_list_base
    return {
        "blockquote_depth": parsed["blockquote_depth"],
        "list_markers": list_markers,
        "list_marker_positions": parsed["list_marker_positions"],
        "container_marker_positions": parsed["container_marker_positions"],
        "list_indent": list_indent,
        "list_base": list_base,
    }


def raw_block_has_markdown_container(container):
    """Return whether a raw HTML block sits inside a Markdown container.

    A top-level raw HTML block has no container prefixes. Its lines are raw
    content, so a ">" is a literal character there and not a quote prefix.
    """
    if not container:
        return False
    if container.get("blockquote_depth"):
        return True
    if container.get("list_markers"):
        return True
    return bool(container.get("list_indent"))


def markdown_raw_block_content(line, container):
    """Return the raw content of a line inside a raw HTML block.

    Only the prefixes that own the block are removed. A deeper container
    prefix stays literal content, so the line is not blank.
    """
    parsed = parse_markdown_container(line)
    depth = container.get("blockquote_depth", 0)
    if parsed["blockquote_depth"] <= depth:
        return parsed["content"]
    expanded = line.expandtabs(4)
    position = 0
    for _ in range(depth):
        blockquote = re.match(r"[ ]{0,3}>[ ]?", expanded[position:])
        if not blockquote:
            return parsed["content"]
        position += blockquote.end()
    content = expanded[position:]
    indent = container.get("list_indent", 0)
    if indent:
        leading = len(content) - len(content.lstrip(" "))
        if leading >= indent:
            content = content[indent:]
    return content


def html_tag_end(source, start=0):
    if start >= len(source) or source[start] != "<":
        return None
    name_start = start + 1
    if name_start < len(source) and source[name_start] == "/":
        name_start += 1
    name_end = name_start
    while name_end < len(source) and (
        source[name_end].isalnum() or source[name_end] == "-"
    ):
        name_end += 1
    if (
        name_end == name_start
        or name_end >= len(source)
        or source[name_end] not in " \t\r\n/>"
    ):
        return None
    quote = None
    cursor = name_end
    while cursor < len(source):
        character = source[cursor]
        if quote:
            if character == quote:
                quote = None
        elif character in "\"'":
            quote = character
        elif character == ">":
            return cursor + 1
        cursor += 1
    return None


def html_tag_only(source):
    end = html_tag_end(source)
    return end is not None and not source[end:].strip()


def markdown_hidden_html_ranges(source):
    """Return source ranges occupied by hidden or non-rendered HTML subtrees."""
    code_ranges = markdown_code_span_ranges(source)
    nonrendered = {
        "canvas",
        "datalist",
        "iframe",
        "listing",
        "math",
        "noembed",
        "noframes",
        "noscript",
        "optgroup",
        "option",
        "plaintext",
        "script",
        "select",
        "style",
        "svg",
        "template",
        "textarea",
        "title",
        "xmp",
    }
    void_tags = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
    stack = []
    ranges = []
    next_frame_id = 0

    def append_without(start, end, exclusions):
        if end <= start:
            return
        cursor = start
        for exclusion_start, exclusion_end in sorted(exclusions):
            if exclusion_end <= cursor:
                continue
            if exclusion_start >= end:
                break
            if exclusion_start > cursor:
                ranges.append((cursor, min(exclusion_start, end)))
            cursor = max(cursor, exclusion_end)
            if cursor >= end:
                break
        if cursor < end:
            ranges.append((cursor, end))

    def close_frames(frames, ancestors, end):
        for index, frame in enumerate(frames):
            outer_frames = ancestors + frames[:index]
            if frame["visibility_visible"]:
                for ancestor in outer_frames:
                    if ancestor["visibility_hidden"]:
                        ancestor["visibility_overrides"].append((frame["start"], end))
            if frame["summary_details_id"] is not None:
                for ancestor in outer_frames:
                    if ancestor["id"] == frame["summary_details_id"]:
                        ancestor["summary_ranges"].append((frame["start"], end))
                        break

        for frame in frames:
            frame_end = end
            if frame["hidden"] or frame["nonrendered"]:
                ranges.append((frame["start"], frame_end))
            if frame["visibility_hidden"]:
                append_without(
                    frame["start"],
                    frame_end,
                    frame["visibility_overrides"],
                )
            if frame["closed_details"]:
                append_without(
                    frame["start"],
                    frame_end,
                    frame["summary_ranges"],
                )

    index = 0
    while index < len(source):
        start = source.find("<", index)
        if start < 0:
            break
        if markdown_is_escaped(source, start):
            # An escaped opening angle bracket is literal Markdown text.
            index = start + 1
            continue
        # HTML-looking text inside a code span is literal, not a hidden context.
        if any(
            range_start <= start < range_end
            for range_start, range_end, _ in code_ranges
        ):
            index = start + 1
            continue
        end = html_tag_end(source, start)
        if end is None:
            index = start + 1
            continue
        tag = source[start:end]
        name_match = re.match(r"<\s*/?\s*([A-Za-z][A-Za-z0-9-]*)", tag)
        if not name_match:
            index = end
            continue
        name = name_match.group(1).lower()
        if tag.lstrip().startswith("</"):
            for stack_index in range(len(stack) - 1, -1, -1):
                if stack[stack_index]["tag"] != name:
                    continue
                popped = stack[stack_index:]
                close_frames(popped, stack[:stack_index], end)
                del stack[stack_index:]
                break
        else:
            has_open, _ = html_first_attribute(tag, "open")
            has_popover, _ = html_first_attribute(tag, "popover")
            has_hidden, _ = html_first_attribute(tag, "hidden")
            has_style, style = html_first_attribute(tag, "style")
            style = unescape(style or "")
            hidden = (
                has_hidden
                or has_popover
                or (name == "dialog" and not has_open)
                or (has_style and style_hides_content_except_visibility(style))
            )
            visibility = (
                effective_inline_style(style).get("visibility", "").strip().lower()
            )
            visibility_hidden = visibility in {"hidden", "collapse"}
            visibility_visible = visibility == "visible"
            closed_details = name == "details" and not has_open
            summary_details_id = None
            if (
                name == "summary"
                and stack
                and stack[-1]["tag"] == "details"
                and stack[-1]["closed_details"]
                and not stack[-1]["summary_slot_used"]
            ):
                summary_details_id = stack[-1]["id"]
                stack[-1]["summary_slot_used"] = True

            nonrendered_element = name in nonrendered
            self_closing = tag[:-1].rstrip().endswith("/")
            if name not in void_tags and not (
                self_closing and name in {"math", "svg"}
            ):
                frame_id = next_frame_id
                next_frame_id += 1
                stack.append(
                    {
                        "id": frame_id,
                        "tag": name,
                        "start": start,
                        "hidden": hidden,
                        "nonrendered": nonrendered_element,
                        "visibility_hidden": visibility_hidden,
                        "visibility_visible": visibility_visible,
                        "visibility_overrides": [],
                        "closed_details": closed_details,
                        "summary_details_id": summary_details_id,
                        "summary_slot_used": False,
                        "summary_ranges": [],
                    }
                )
        index = end
    if stack:
        close_frames(stack, [], len(source))
    return sorted(ranges)


def strip_markdown_code_and_comments(markdown):
    raw_block_tags = {
        "address",
        "article",
        "aside",
        "base",
        "basefont",
        "blockquote",
        "body",
        "caption",
        "center",
        "code",
        "col",
        "colgroup",
        "dd",
        "details",
        "dialog",
        "dir",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "frame",
        "frameset",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "header",
        "hr",
        "html",
        "iframe",
        "legend",
        "li",
        "link",
        "main",
        "menu",
        "menuitem",
        "nav",
        "noframes",
        "noscript",
        "ol",
        "optgroup",
        "option",
        "p",
        "param",
        "search",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "template",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "track",
        "ul",
    }
    raw_block_pattern = re.compile(
        rf"^</?(?:{'|'.join(sorted(raw_block_tags))})(?=[ \t/>])",
        re.IGNORECASE,
    )

    lines = []
    fence = None
    raw_text_tag = None
    raw_text_container = None
    raw_block_until_blank = False
    raw_block_container = None
    processing_instruction = None
    comment_until_close = None
    previous_blank = True
    paragraph_open = False
    previous_quote_depth = 0
    in_table = False
    indented_code = False
    active_list_indent = None
    active_list_base = 0

    for line in markdown.splitlines():
        if processing_instruction is not None:
            parsed = parse_markdown_container(line)
            if markdown_container_exits(parsed, processing_instruction):
                # The instruction ends with its opening Markdown container.
                # Reprocess this exact line in the surrounding context.
                processing_instruction = None
            else:
                close = line.find("?>")
                if close < 0:
                    # A processing instruction does not end at a blank line.
                    lines.append(mask_markdown_line(line))
                    previous_blank = True
                    paragraph_open = False
                    in_table = False
                    continue
                # The complete physical closing line belongs to the raw HTML
                # block, including any Markdown-looking text after the closer.
                processing_instruction = None
                lines.append("")
                previous_blank = True
                paragraph_open = False
                in_table = False
                continue
        if raw_text_tag:
            raw_parsed = parse_markdown_container(line)
            if markdown_container_exits(raw_parsed, raw_text_container):
                # The raw-text block ends with its opening Markdown container.
                # The current line must be processed again outside the block.
                raw_text_tag = None
                raw_text_container = None
            else:
                if re.search(
                    rf"</{raw_text_tag}[ \t]*>", line, flags=re.IGNORECASE
                ):
                    raw_text_tag = None
                    raw_text_container = None
                    previous_blank = True
                continue
        if raw_block_until_blank:
            if raw_block_has_markdown_container(raw_block_container):
                raw_parsed = parse_markdown_container(line)
                raw_exits = markdown_container_exits(raw_parsed, raw_block_container)
                raw_content = markdown_raw_block_content(
                    line, raw_block_container
                )
            else:
                # A top-level raw HTML block has no Markdown container. Its
                # lines are raw content: a ">" is a literal character there and
                # not a quote prefix, so it does not make the line blank.
                raw_exits = False
                raw_content = line
            if raw_exits:
                # The raw HTML block ends with its opening Markdown container.
                # The current line must be processed again outside the block.
                raw_block_until_blank = False
                raw_block_container = None
            elif not raw_content.strip():
                # A raw HTML block ends at the first blank line. The blankness
                # is checked after the Markdown container prefixes are removed,
                # so a quote-only line counts as blank.
                raw_block_until_blank = False
                raw_block_container = None
                previous_blank = True
                continue
            else:
                continue
        if comment_until_close:
            comment_parsed = parse_markdown_container(line)
            if markdown_container_exits(comment_parsed, comment_until_close):
                # The comment block ends with its opening Markdown container.
                # The current line must be processed again outside the comment.
                comment_until_close = None
            else:
                close = line.find("-->")
                if close < 0:
                    lines.append(mask_markdown_line(line))
                    previous_blank = True
                    continue
                # The complete line belongs to the HTML comment block, including
                # any Markdown-looking text after the closing delimiter.
                line = mask_markdown_line(line)
                comment_until_close = None
                previous_blank = True
        if fence:
            fence_parsed = parse_markdown_container(line)
            exits_fence = markdown_container_exits(fence_parsed, fence)
            if exits_fence:
                # A quoted/list-item fence ends with its container. The current
                # line must then be processed again outside the old fence.
                fence = None
            else:
                candidate = markdown_fence_candidate(line, fence)
                if candidate:
                    _, marker, suffix = candidate
                    if (
                        marker[0] == fence["marker"]
                        and len(marker) >= fence["length"]
                        and not suffix.strip(" \t")
                    ):
                        fence = None
                        previous_blank = True
                        paragraph_open = False
                continue

        parsed = parse_markdown_container(line)
        content = parsed["content"]
        quote_depth = parsed["blockquote_depth"]
        if quote_depth != previous_quote_depth:
            # A new quote container starts a fresh paragraph context.
            paragraph_open = False
            active_list_indent = None
            active_list_base = 0
            in_table = False
        if parsed["list_markers"]:
            # A new list item starts a fresh paragraph context.
            paragraph_open = False
            active_list_indent = parsed["list_indent"]
            in_table = False
        previous_quote_depth = quote_depth
        fence_candidate = markdown_fence_candidate(line)
        if fence_candidate:
            _, fence_marker, fence_suffix = fence_candidate
            if fence_marker[0] == "`" and "`" in fence_suffix:
                fence_candidate = None
        if "<!--" in content and fence_candidate is None:
            code_ranges = markdown_code_span_ranges(line)
            if markdown_has_comment_outside_code(line, code_ranges):
                opener = markdown_unclosed_comment_start(line, code_ranges)
                if opener is not None:
                    comment_until_close = markdown_container_context(
                        parsed,
                        content,
                        active_list_indent,
                        active_list_base,
                    )
                    line = line[:opener] + mask_markdown_line(line[opener:])
                    lines.append(line)
                    previous_blank = True
                    paragraph_open = False
                    continue
                if re.match(r"^[ ]{0,3}<!--", content):
                    # A block-comment opener after permitted indentation starts
                    # an HTML block whose complete line is raw HTML, even when
                    # the comment closes mid-line.
                    line = mask_markdown_line(line)
                else:
                    line = mask_html_comments(line, "\ue102", code_ranges)
                parsed = parse_markdown_container(line)
                content = parsed["content"]

        blank = not content.replace("\ue102", "").strip()
        leading = len(content) - len(content.lstrip(" "))
        if blank:
            if indented_code:
                previous_blank = True
                continue
            lines.append("")
            previous_blank = True
            paragraph_open = False
            in_table = False
            continue
        if active_list_indent is not None and leading < active_list_indent:
            # A dedented block start leaves the active list item. Plain text
            # may still be a lazy paragraph continuation, but an HTML block
            # cannot interrupt that paragraph from outside the list item.
            paragraph_open = False
        if markdown_is_table_delimiter_row(content):
            in_table = True
            paragraph_open = False
        elif in_table:
            # Table rows are a block and cannot be interrupted by a type-7
            # HTML block until the table ends.
            paragraph_open = False

        if parsed["list_markers"]:
            active_list_indent = parsed["list_indent"]
            active_list_base = parsed["list_base"]
            relative_leading = leading
        elif active_list_indent is not None:
            if leading < active_list_indent:
                active_list_indent = None
                active_list_base = 0
                relative_leading = leading
            else:
                relative_leading = leading - active_list_indent
        else:
            relative_leading = leading
        if indented_code:
            if relative_leading >= 4:
                paragraph_open = False
                continue
            indented_code = False
        elif relative_leading >= 4 and (previous_blank or not lines):
            indented_code = True
            paragraph_open = False
            lines.append("")
            continue

        candidate = fence_candidate or markdown_fence_candidate(line)
        if candidate:
            parsed, marker, suffix = candidate
            if marker[0] != "`" or "`" not in suffix:
                fence = {
                    "marker": marker[0],
                    "length": len(marker),
                    "blockquote_depth": parsed["blockquote_depth"],
                    "list_markers": parsed["list_markers"],
                    "list_marker_positions": parsed["list_marker_positions"],
                    "list_indent": parsed["list_indent"],
                    "list_base": parsed["list_base"],
                }
                previous_blank = True
                paragraph_open = False
                in_table = False
                lines.append("")
                continue

        stripped = content.lstrip(" ")
        if relative_leading <= 3:
            raw_text = re.match(
                r"^<(script|pre|style|textarea|xmp)(?=[ \t/>])",
                stripped,
                flags=re.IGNORECASE,
            )
            if raw_text:
                tag = raw_text.group(1).lower()
                if not re.search(
                    rf"</{tag}[ \t]*>", stripped, flags=re.IGNORECASE
                ):
                    raw_text_tag = tag
                    raw_text_container = markdown_container_context(
                        parsed,
                        content,
                        active_list_indent,
                        active_list_base,
                    )
                previous_blank = True
                paragraph_open = False
                in_table = False
                lines.append("")
                continue
            if re.match(r"^<\?", stripped):
                close = stripped.find("?>")
                if close < 0:
                    processing_instruction = markdown_container_context(
                        parsed,
                        content,
                        active_list_indent,
                        active_list_base,
                    )
                else:
                    processing_instruction = None
                # A processing instruction is a raw HTML block. Its complete
                # physical line, including text after the closer, stays raw.
                previous_blank = True
                paragraph_open = False
                in_table = False
                lines.append("")
                continue
            if (
                raw_block_pattern.match(stripped)
                or re.match(r"^<!", stripped)
                or (not paragraph_open and html_tag_only(stripped))
            ):
                raw_block_until_blank = True
                raw_block_container = markdown_container_context(
                    parsed,
                    content,
                    active_list_indent,
                    active_list_base,
                )
                previous_blank = True
                paragraph_open = False
                in_table = False
                lines.append("")
                continue

        if markdown_is_block_boundary_line(content):
            lines.append(line)
            # Every block boundary ends the current paragraph. The next line
            # may therefore begin an indented-code block, including after a
            # setext heading underline or a thematic break.
            previous_blank = True
            indented_code = False
            paragraph_open = False
            in_table = False
            continue

        lines.append(line)
        previous_blank = False
        paragraph_open = not in_table

    return "\n".join(lines)


def protect_markdown_code_spans(label):
    ranges = markdown_code_span_ranges(label)
    if not ranges:
        return label, {}
    parts = []
    rendered_spans = {}
    cursor = 0
    for index, (start, end, content) in enumerate(ranges):
        parts.append(label[cursor:start])
        token = f"\ue000{index}\ue001"
        rendered_spans[token] = render_markdown_code_span(content)
        parts.append(token)
        cursor = end
    parts.append(label[cursor:])
    return "".join(parts), rendered_spans


def protect_markdown_escapes(label):
    escaped = {}

    def replace_escape(match):
        token = f"\ue100{len(escaped)}\ue101"
        escaped[token] = match.group(1)
        return token

    return re.sub(
        r"\\([\\`*{}\[\]()#+\-.!_<>~|])",
        replace_escape,
        label,
    ), escaped


def strip_balanced_markdown_emphasis(label):
    # Only whole-label wrappers are accepted. This avoids treating unmatched or
    # intraword punctuation as formatting while keeping the documented subset
    # deterministic.
    wrappers = (
        ("***", "***"),
        ("___", "___"),
        ("**", "**"),
        ("__", "__"),
        ("~~", "~~"),
        ("~", "~"),
        ("*", "*"),
        ("_", "_"),
    )
    for opening, closing in wrappers:
        if (
            len(label) >= len(opening) + len(closing)
            and label.startswith(opening)
            and label.endswith(closing)
        ):
            return label[len(opening) : -len(closing)]
    return label


def commonmark_unescape(text):
    # Browsers resolve numeric character references with the HTML5 rules.
    # The number of digits is not limited: a decimal reference may use any
    # number of digits and a hexadecimal reference any number of hex digits.
    # A reference outside the Unicode range resolves to U+FFFD.
    entity = re.compile(
        r"&(?:#[xX]([0-9A-Fa-f]+)|#([0-9]+)|"
        r"([A-Za-z][A-Za-z0-9]+));"
    )

    def replace(match):
        if match.group(3) is not None:
            return html5.get(match.group(0)[1:], match.group(0))
        decimal = match.group(2) is not None
        digits = match.group(2) if decimal else match.group(1)
        base = 10 if decimal else 16
        if len(digits) <= 7:
            # The reference is short enough for the integer conversion of
            # `html.unescape`.
            return unescape(match.group(0))
        stripped = digits.lstrip("0")
        if not stripped or len(stripped) > 7:
            # The value is outside the Unicode range. The browser resolves
            # the reference to the replacement character.
            return "\ufffd"
        # The leading zeros do not change the value. The shortened reference
        # resolves to the same character and stays short enough for the
        # integer conversion.
        if decimal:
            return unescape(f"&#{int(stripped, 10)};")
        return unescape(f"&#x{int(stripped, 16):x};")

    return entity.sub(replace, text)


def plain_markdown_label(label):
    label, rendered_spans = protect_markdown_code_spans(label)
    label = label.replace("\ue102", "")
    label, escaped = protect_markdown_escapes(label)
    if re.search(r"</?[A-Za-z][^<>]*>", label):
        return None
    label = strip_balanced_markdown_emphasis(label)
    for token, character in escaped.items():
        label = label.replace(token, character)
    label = commonmark_unescape(label)
    for token, rendered in rendered_spans.items():
        label = label.replace(token, rendered)
    return re.sub(r"[ \t\n\f\r]+", " ", label).strip(" \t\n\f\r")


def has_markdown_contact_link(markdown, email):
    source = mask_markdown_definition_blocks(
        strip_markdown_code_and_comments(markdown)
    )
    hidden_ranges = markdown_hidden_html_ranges(source)
    raw_html_ranges = markdown_inline_html_ranges(source)
    masked = mask_markdown_code_spans(
        source, markdown_code_span_ranges(source)
    )
    masked = mask_markdown_image_descriptions(masked)
    masked = mask_html_tags(masked)
    links = markdown_inline_links(source, masked)
    expected_destination = f"mailto:{email}"
    for link in links:
        if any(
            range_start <= link["label_start"] < range_end
            for range_start, range_end in hidden_ranges
        ):
            continue
        if any(
            range_start <= link["label_start"] < range_end
            for range_start, range_end in raw_html_ranges
        ):
            # The link is part of a raw HTML element and not a top-level
            # Markdown link.
            continue
        if link["angle_destination"] or link["has_title"]:
            # The supported contract is limited to a plain literal inline
            # link. An expanded destination or a link title can render a
            # different label than the source suggests.
            continue
        label = source[link["label_start"] : link["label_end"]]
        if (
            link["destination"] == expected_destination
            and plain_markdown_label(label) == email
        ):
            return True
    return False


checks = []


def check(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


ROOT_ENGINE = (ROOT / "robot-navigation.js").read_text(encoding="utf-8").strip()

check(
    "Root RobotNav copy matches algorithm source",
    ROOT_ENGINE == JS,
    f"root={len(ROOT_ENGINE)} chars; algorithm={len(JS)} chars",
)

standalone_syntax = subprocess.run(
    ["node", "--check", "-"], input=JS, capture_output=True, text=True
)
check(
    "Standalone JavaScript syntax",
    standalone_syntax.returncode == 0,
    (standalone_syntax.stderr or standalone_syntax.stdout).strip(),
)

android_engine = ANDROID_ASSETS / "robot-navigation.js"
check(
    "Android RobotNav asset matches algorithm source",
    android_engine.is_file()
    and android_engine.read_text(encoding="utf-8").strip() == JS,
    f"asset exists={android_engine.is_file()}",
)

check("HTML document has one html root", len(re.findall(r"<html\b", HTML, re.I)) == 1)
check(
    "Android HTML asset matches index.html byte for byte",
    ANDROID_HTML.is_file() and ANDROID_HTML.read_bytes() == HTML_BYTES,
)
check(
    "RobotNav loads via standalone script tag",
    '<script src="robot-navigation.js"' in HTML
    and "RobotNav v2.9.5" in JS
    and "RobotNav v2.7.0" not in HTML,
)
check(
    "Standalone engine has no fetch/XHR/WebSocket",
    not re.search(r"\b(?:fetch\s*\(|XMLHttpRequest\b|WebSocket\b)", JS),
)
check(
    "Version chain is consistent (DATA, title, manifest, sw.js, package)",
    DATA_VERSION
    == MANIFEST_VERSION
    == SW_VERSION
    == PKG_VERSION
    and DATA_VERSION in HTML_TITLE,
    f"DATA={DATA_VERSION}; manifest={MANIFEST_VERSION}; sw={SW_VERSION}; tests={PKG_VERSION}; title={HTML_TITLE!r}",
)
check("No polling interval used", not re.search(r"\bsetInterval\s*\(", JS))
check(
    "No self-scheduling animation loop used",
    "requestAnimationFrame(flush)" in JS and "requestAnimationFrame(update)" not in JS,
)

for component in [
    "DOM Inventory",
    "Obstacle Cache",
    "Position Planner",
    "Motion Controller",
    "Event Scheduler",
]:
    check(
        f"Architecture component: {component}",
        component.lower() in ARCHITECTURE.lower(),
    )

for feature in [
    "dirtyFlags |= flags",
    "processing = true",
    "requestAnimationFrame(flush)",
    "mutationObserver.disconnect()",
    "resizeObserver.disconnect()",
    "position === 'sticky'",
    "RobotNav.destroy",
]:
    check(f"Engine feature: {feature}", feature in JS)


def same_file(relative):
    root_file = ROOT / relative
    android_file = ANDROID_ASSETS / relative
    return (
        root_file.is_file()
        and android_file.is_file()
        and root_file.read_bytes() == android_file.read_bytes()
    )


def webp_names(base):
    directory = base / "bg"
    found = {}
    for size in ("d", "m"):
        folder = directory / size
        found[size] = sorted(path.name for path in folder.glob("*.webp")) if folder.is_dir() else []
    return found


root_frames = webp_names(ROOT)
android_frames = webp_names(ANDROID_ASSETS)
frame_files = [
    Path("bg") / size / name
    for size, names in root_frames.items()
    for name in names
]
pwa_parity = all(same_file(name) for name in PWA_FILES) and all(
    same_file(path.as_posix()) for path in frame_files
)
check(
    "Root and Android PWA assets match byte for byte",
    pwa_parity and root_frames == android_frames and root_frames["d"] == root_frames["m"] and len(root_frames["d"]) == 29,
    f"frames={len(root_frames['d'])}",
)
check(
    "Root PWA shell files and .nojekyll exist",
    all((ROOT / name).is_file() for name in PWA_FILES) and (ROOT / ".nojekyll").is_file(),
)

try:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as error:
    manifest = {}
    manifest_error = str(error)
else:
    manifest_error = ""
icon_specs = {
    ("./icon-192.png", "192x192", "any"),
    ("./icon-512.png", "512x512", "any"),
    ("./icon-512-maskable.png", "512x512", "maskable"),
}
icon_found = {
    (item.get("src"), item.get("sizes"), item.get("purpose"))
    for item in manifest.get("icons", [])
    if isinstance(item, dict)
}
check(
    "PWA manifest uses relative scope and start_url",
    manifest.get("start_url") == "./"
    and manifest.get("scope") == "./"
    and manifest.get("display") == "standalone"
    and manifest.get("id") == "./"
    and not str(manifest.get("start_url", "")).startswith("/")
    and not str(manifest.get("scope", "")).startswith("/"),
    manifest_error,
)
check(
    "PWA manifest icons are relative and present",
    icon_specs <= icon_found
    and all((ROOT / src.removeprefix("./")).is_file() for src, _, _ in icon_specs),
)

sw_text = (ROOT / "sw.js").read_text(encoding="utf-8") if (ROOT / "sw.js").is_file() else ""
frame_match = re.search(r"var FRAMES = (\[[\s\S]*?\]);", sw_text)
try:
    sw_frames = json.loads(frame_match.group(1)) if frame_match else []
except json.JSONDecodeError:
    sw_frames = []
check(
    "Service worker cache version is current",
    "var VERSION = '2.9.5';" in sw_text
    and f"var BUILD = '{SERVICE_WORKER_BUILD}';" in sw_text
    and "anfoevo_v2_cache_" in sw_text
    and "robotnav-v2.8.0" not in sw_text,
)
check(
    "Service worker precaches relative core assets and both frame sets",
    all(token in sw_text for token in ("'./'", "'./index.html'", "'./manifest.json'", "'./bg/d/'", "'./bg/m/'"))
    and sw_frames == root_frames["d"] == root_frames["m"]
    and not re.search(r"""['"]/(?:index\.html|manifest\.json|sw\.js|icon-)""", sw_text),
    f"frames={len(sw_frames)}",
)

pwa_scripts = [
    block
    for block in re.findall(r"<script>([\s\S]*?)</script>", HTML)
    if "serviceWorker.register" in block
]
registration = pwa_scripts[0] if len(pwa_scripts) == 1 else ""
register_at = registration.find("serviceWorker.register")
check(
    "Service worker registration is limited to http(s) and skips android_asset",
    len(pwa_scripts) == 1
    and HTML.count("serviceWorker.register") == 1
    and "file:" in registration
    and "register('./sw.js')" in registration
    and 0 <= registration.find("http:") < register_at
    and 0 <= registration.find("https:") < register_at
    and 0 <= registration.find("android_asset") < register_at,
)
check(
    "index.html links manifest and icons with relative URLs",
    '<link rel="manifest" href="./manifest.json">' in HTML
    and '<link rel="icon" href="./icon-192.png"' in HTML
    and '<link rel="apple-touch-icon" href="./icon-192.png">' in HTML
    and 'href="/manifest.json"' not in HTML
    and 'href="data:,"' not in HTML,
)
impressum_parser = parse_impressum_html(HTML, CONTACT_EMAIL, "imp-h")
impressum_text = (
    "".join(impressum_parser.scope_text) if impressum_parser is not None else ""
)
required_provider_details = (PROVIDER_NAME, PROVIDER_ADDRESS, CONTACT_EMAIL)
html_has_provider_details = (
    impressum_parser is not None
    and impressum_parser.found
    and "v2.9.5" in impressum_text
    and "v2.7.0" not in impressum_text
    and "§ 5 DDG" in impressum_text
    and all(detail in impressum_text for detail in required_provider_details)
    and PLACEHOLDER not in impressum_text
)
markdown_has_provider_details = (
    "§ 5 DDG" in IMPRESSUM_MD
    and all(detail in IMPRESSUM_MD for detail in required_provider_details)
    and has_markdown_contact_link(IMPRESSUM_MD, CONTACT_EMAIL)
    and PLACEHOLDER not in IMPRESSUM_MD
)
check(
    "Impressum contains the required DDG provider details",
    html_has_provider_details and markdown_has_provider_details,
)
prepare_script = ROOT / "scripts" / "prepare-pages-surface.sh"
prepare_text = prepare_script.read_text(encoding="utf-8") if prepare_script.is_file() else ""
check(
    "Pages prepare script copies a web-only surface and does not publish",
    "dist/pages" in prepare_text
    and "IMPRESSUM.md" in prepare_text
    and "android" in prepare_text
    and "tests" in prepare_text
    and "Gradle" in prepare_text
    and "does not enable GitHub Pages" in prepare_text
    and ".pages-surface" in prepare_text
    and "anfoevo-pages-surface" in prepare_text
    and prepare_text.find("Refusing to delete") != -1
    and prepare_text.find("Refusing to delete") < prepare_text.find("rm -rf"),
)


class _SubpathHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        prefix = "/AnFoVO-Lernkompendium"
        if path != prefix and not path.startswith(prefix + "/"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        relative = path[len(prefix):].lstrip("/")
        if relative == "":
            relative = "index.html"
        candidate = (ROOT / relative).resolve()
        root_resolved = ROOT.resolve()
        if candidate != root_resolved and root_resolved not in candidate.parents:
            self.send_error(403)
            return
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = candidate.read_bytes()
        content_type = {
            ".html": "text/html",
            ".js": "text/javascript",
            ".json": "application/json",
            ".png": "image/png",
            ".webp": "image/webp",
        }.get(candidate.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def fetch(url):
    last_error = ""
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                return response.status, response.read(), response.headers.get_content_type()
        except urllib.error.HTTPError as error:
            return error.code, error.read(), ""
        except (OSError, urllib.error.URLError) as error:
            last_error = f"{url}: {error!r}"
            if attempt < 4:
                time.sleep(0.05)
    return 0, b"", last_error


def pages_subpath_detail():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SubpathHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}/AnFoVO-Lernkompendium"
    try:
        page_status, page, page_type = fetch(base + "/")
        manifest_status, manifest_body, _ = fetch(base + "/manifest.json")
        worker_status, worker_body, _ = fetch(base + "/sw.js")
        icon_status, icon_body, icon_type = fetch(base + "/icon-192.png")
        frame_status, frame_body, frame_type = fetch(base + "/bg/d/r00.webp")
        mobile_status, _, _ = fetch(base + "/bg/m/z13.webp")
        marker_status, _, _ = fetch(base + "/.nojekyll")
        outside_status, _, _ = fetch(f"http://127.0.0.1:{port}/manifest.json")
        served_manifest = json.loads(manifest_body.decode("utf-8"))
        ok = (
            page_status == 200
            and page_type == "text/html"
            and b'href="./manifest.json"' in page
            and b"register('./sw.js')" in page
            and manifest_status == 200
            and served_manifest.get("start_url") == "./"
            and served_manifest.get("scope") == "./"
            and worker_status == 200
            and SERVICE_WORKER_BUILD.encode("utf-8") in worker_body
            and icon_status == 200
            and icon_type == "image/png"
            and icon_body.startswith(b"\x89PNG")
            and frame_status == 200
            and frame_type == "image/webp"
            and frame_body.startswith(b"RIFF")
            and mobile_status == 200
            and marker_status == 200
            and outside_status == 404
        )
        return ok, f"page={page_status}/{page_type} manifest={manifest_status} worker={worker_status} icon={icon_status}/{icon_type} frame={frame_status}/{frame_type} mobile={mobile_status} nojekyll={marker_status} outside={outside_status}"
    except (OSError, json.JSONDecodeError, urllib.error.URLError) as error:
        return False, str(error)
    finally:
        server.shutdown()
        server.server_close()


subpath_ok, subpath_detail = pages_subpath_detail()
check(
    "Pages subpath serves manifest, worker, icon, and background frames",
    subpath_ok,
    subpath_detail,
)

failed = [item for item in checks if not item["ok"]]
passed = len(checks) - len(failed)
report = {
    "version": "2.9.5",
    "static_checks": len(checks),
    "passed": passed,
    "failed": len(failed),
    "checks": checks,
}

import argparse

parser = argparse.ArgumentParser(description="Static build verification for the Lernkompendium PWA.")
parser.add_argument(
    "--out",
    default=None,
    help="Verzeichnis fuer die Testberichte (Default: build/verify/ - gitignoriert, kein Tree-Drift). "
    "Fuer ein Release bewusst ein Release-Verzeichnis waehen und die Berichte committen.",
)
args = parser.parse_args()
OUT_DIR = Path(args.out) if args.out else ROOT / "build" / "verify"
OUT_DIR.mkdir(parents=True, exist_ok=True)
REPORT_JSON = OUT_DIR / "TESTBERICHT_v2.9.5.json"
REPORT_TXT = OUT_DIR / "TESTBERICHT_v2.9.5.txt"

REPORT_JSON.write_text(
    json.dumps(report, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
REPORT_TXT.write_text(
    "\n".join(
        ("PASS" if item["ok"] else "FAIL")
        + " "
        + item["name"]
        + ((" — " + item["detail"]) if item["detail"] else "")
        for item in checks
    )
    + f"\n\nStatische Prüfungen: {passed} bestanden, {len(failed)} fehlgeschlagen.\n",
    encoding="utf-8",
)

print(
    json.dumps(
        {"passed": passed, "failed": len(failed), "failed_checks": failed},
        ensure_ascii=False,
        indent=2,
    )
)
sys.exit(1 if failed else 0)
