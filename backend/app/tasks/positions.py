"""Works out where a card goes in its board column. Plain Python, no database.

A position is text: 8 digits, plus an optional ending made of 0-9, A-Z and a-z that never ends
in "0". Plain text order is the card order, which is how PostgreSQL sorts it too (COLLATE "C").
Adding a card at either end only changes the number, so positions stay short. Between two cards
there is always room, because the ending can get longer.
"""

DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"  # in plain text order
WIDTH = 8
FIRST = 50_000_000  # in the middle, so there's room to add cards on both sides
LAST = 99_999_999


def position_between(low: str | None, high: str | None) -> str:
    """A position after `low` and before `high`. None means there's no card on that side."""
    if low is None and high is None:
        return _number(FIRST)
    if low is None:
        n, ending = _split(high)
        if n > 1:
            return _number(n - 1)
        # Never use plain "00000000": nothing could go before it.
        return _number(0) + _ending_between("", ending if n == 0 else None)
    if high is None:
        n, ending = _split(low)
        return _number(n + 1) if n < LAST else _number(n) + _ending_between(ending, None)
    if low >= high:
        raise ValueError("low must come before high")
    (a, low_ending), (b, high_ending) = _split(low), _split(high)
    if b - a > 1:
        return _number((a + b) // 2)
    if a == b:
        return _number(a) + _ending_between(low_ending, high_ending)
    if high_ending:
        return _number(b)  # the number alone comes before the same number with an ending
    return _number(a) + _ending_between(low_ending, None)


def _number(n: int) -> str:
    return f"{n:0{WIDTH}d}"


def _split(position: str) -> tuple[int, str]:
    return int(position[:WIDTH]), position[WIDTH:]


def _ending_between(low: str, high: str | None) -> str:
    """The shortest simple ending between two others. None means there's no upper limit."""
    if high is not None:
        # Keep the part they share. A missing character in `low` counts as "0".
        shared = 0
        while (low[shared] if shared < len(low) else "0") == high[shared]:
            shared += 1
        if shared:
            return high[:shared] + _ending_between(low[shared:], high[shared:])
    a = DIGITS.index(low[0]) if low else 0
    b = DIGITS.index(high[0]) if high is not None else len(DIGITS)
    if b - a > 1:
        return DIGITS[(a + b) // 2]
    # The first characters are next to each other, so there's no single character between them.
    if high is not None and len(high) > 1:
        return high[0]
    return DIGITS[a] + _ending_between(low[1:], None)
