from functools import lru_cache
from typing import Mapping

from textual.color import Color, ColorParseError

TEXT_CONTRAST = 4.5
"""Minimum contrast for text (WCAG AA)."""
CONTROL_CONTRAST = 3.0
"""Minimum contrast for focus borders and scrollbars (WCAG AA)."""

BLACK = Color(0, 0, 0)
WHITE = Color(255, 255, 255)


def contrast_ratio(color1: Color, color2: Color) -> float:
    """Get the WCAG contrast ratio of two opaque colors, between 1 and 21."""

    def luminance(color: Color) -> float:
        red, green, blue = (
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
            for channel in color.normalized
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    dark, light = sorted((luminance(color1), luminance(color2)))
    return (light + 0.05) / (dark + 0.05)


def readable(
    color: Color, toward: Color, backgrounds: tuple[Color, ...], minimum: float
) -> Color:
    """Move a color toward another, then toward black or white, until it has enough contrast.

    Args:
        color: Initial color.
        toward: Color to move toward.
        backgrounds: Backgrounds the color will be seen on.
        minimum: Minimum contrast ratio against every background.

    Returns:
        The first color with enough contrast, or black or white if there is none.
    """

    def contrast(candidate: Color) -> float:
        return min(contrast_ratio(candidate, background) for background in backgrounds)

    # Some themes have text with too little contrast, so continue past it
    extreme = max(BLACK, WHITE, key=contrast)
    for start, end in ((color, toward), (toward, extreme)):
        for step in range(21):
            candidate = start.blend(end, step / 20)
            if contrast(candidate) >= minimum:
                return candidate
    return extreme


@lru_cache(maxsize=32)
def _blend_tokens(
    background: str, foreground: str, primary: str, secondary: str
) -> dict[str, str] | None:
    try:
        colors = [
            Color.parse(color) for color in (background, foreground, primary, secondary)
        ]
    except ColorParseError:
        return None
    if any(color.ansi is not None or color.a != 1 for color in colors):
        return None
    base, text, focus, focus_alt = colors
    # Raise as far as body text stays readable
    for amount in (0.06, 0.05, 0.04, 0.03):
        raised = base.blend(text, amount)
        if contrast_ratio(text, raised) >= TEXT_CONTRAST:
            break
    surfaces = (base, raised)
    return {
        "ui-raised": raised.hex,
        "ui-line": base.blend(text, 0.2).hex,
        "scrollbar": readable(
            base.blend(text, 0.2), text, (base,), CONTROL_CONTRAST
        ).hex,
        "ui-muted": readable(
            base.blend(text, 0.6), text, surfaces, TEXT_CONTRAST
        ).hex,
        "ui-focus": readable(focus, text, surfaces, CONTROL_CONTRAST).hex,
        "ui-focus-alt": readable(focus_alt, text, surfaces, CONTROL_CONTRAST).hex,
    }


def get_tokens(variables: Mapping[str, str]) -> dict[str, str]:
    """Get Toad's CSS variables for a theme.

    Args:
        variables: CSS variables of the theme.

    Returns:
        Additional CSS variables. All tokens are always present.
    """
    tokens = _blend_tokens(
        variables["background"],
        variables["foreground"],
        variables["primary"],
        variables["secondary"],
    )
    if tokens is None:
        # ANSI themes have no RGB values to blend, and keep their own scrollbars
        return {
            "ui-raised": variables["surface"],
            "ui-line": variables["border-blurred"],
            "ui-muted": variables["foreground"],
            "ui-focus": variables["border"],
            "ui-focus-alt": variables["secondary"],
        }
    background = variables["background"]
    return {
        **tokens,
        "scrollbar-hover": tokens["ui-muted"],
        "scrollbar-active": tokens["ui-focus"],
        "scrollbar-background": background,
        "scrollbar-background-hover": background,
        "scrollbar-background-active": background,
        "scrollbar-corner-color": background,
    }
