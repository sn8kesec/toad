import re


def single_line(text: object) -> str:
    """Replace line breaks and control characters with a space.

    Text from an agent could otherwise break up a row, or reach the terminal as an
    escape sequence.

    Args:
        text: Text, or an object to convert to text.

    Returns:
        Text on a single line.
    """
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+", " ", str(text))
