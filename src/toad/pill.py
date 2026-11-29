from textual.content import Content


def pill(text: Content | str, background: str, foreground: str) -> Content:
    """Format text as a label on a colored background.

    Args:
        text: Label contents as Content object or text.
        background: Background color.
        foreground: Foreground color.

    Returns:
        Label content.
    """
    content = Content(text) if isinstance(text, str) else text
    return Content.assemble(" ", content, " ").stylize(f"{foreground} on {background}")
