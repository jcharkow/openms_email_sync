"""Infer FirstName / LastName from a single free-text "Name" field."""

TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "mx", "miss"}
SUFFIXES = {"phd", "md", "msc", "bsc", "ma", "ba", "jr", "sr", "ii", "iii", "iv"}


def _clean(token: str) -> str:
    return token.replace(".", "").casefold()


def _strip_titles(tokens: list[str]) -> list[str]:
    # Only drop a title if a real name remains after it ("Dr" alone stays).
    while len(tokens) > 1 and _clean(tokens[0]) in TITLES:
        tokens = tokens[1:]
    return tokens


def split_name(raw) -> tuple[str, str]:
    """Return ``(first_name, last_name)``; either may be ``""``.

    Rules (see README): collapse whitespace; drop trailing ", PhD"-style
    suffixes; "Last, First" when a comma remains; drop leading titles;
    first word -> first name, the rest -> last name. Case is kept as typed.
    """
    if not raw:
        return "", ""
    text = " ".join(str(raw).split())

    # Drop trailing comma-separated suffixes: "Jane Doe, PhD" -> "Jane Doe"
    parts = [p.strip() for p in text.split(",")]
    while len(parts) > 1 and (not parts[-1] or all(_clean(t) in SUFFIXES for t in parts[-1].split())):
        parts.pop()
    parts = [p for p in parts if p]
    if not parts:
        return "", ""

    if len(parts) >= 2:
        # "Doe, Jane" / "Doe, Dr. Jane"
        last = parts[0]
        first_tokens = _strip_titles(" ".join(parts[1:]).split())
        return " ".join(first_tokens), last

    tokens = _strip_titles(parts[0].split())
    return tokens[0], " ".join(tokens[1:])
