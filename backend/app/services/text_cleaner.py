import re


def clean_text(text):

    # Normalize line endings
    text = text.replace("\r\n", "\n")
    text = text.replace("\r", "\n")

    # Remove excessive spaces but keep newlines
    text = re.sub(
        r"[ \t]+",
        " ",
        text
    )

    # Remove page headers/footers: a line that is only "Page 4" or
    # "Page 4 of 12". "Page 4" inside body text is kept.
    text = re.sub(
        r"^[^\S\n]*Page[^\S\n]+\d+(?:[^\S\n]+of[^\S\n]+\d+)?[^\S\n]*$",
        "",
        text,
        flags=re.IGNORECASE | re.MULTILINE
    )

    # Collapse multiple blank lines
    text = re.sub(
        r"\n{3,}",
        "\n\n",
        text
    )

    return text.strip()