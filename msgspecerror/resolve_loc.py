"""
Read the names a path text can spell at its start

msgspec writes a field into a path by its encode name, and an encode name may
hold the characters the path uses as syntax: `item.name` is one name that looks
like two segments, `[...]` is one name that looks like a dict placeholder. The
blind split reads the text without a model, so it cuts such a name apart.

This module answers one question: given the path text of the current level and
the names that may stand there, which of them does the text spell? It reads the
text only:

- it never imports a model, a typehint or the data
- it never decides which reading is the right one

A caller that wants a segment the blind split can not produce asks here, gets
every name the text starts with together with the text left after it, and tries
them against the data it holds. The caller walks one level at a time, so it keeps
the location it has read itself: this module is told the current level only, and
never has to know how the levels before it were spelled.
"""


def iter_sub_loc(text, names):
    """
    Yield every name the path text spells at its start.

    msgspec writes a name as `.` + name, so that is the text this function looks
    for: one dot of separator and then the name, whole. The dot is not something
    to strip first. It is the separator of a name and, at the same time, the
    spelling of the empty name: a field named `""` is written as `$.`, one named
    `.` as `$..`. Removing a dot to make matching easier would read those two
    paths as a different one, so the dot is part of every match and nothing in
    `text` is rewritten.

    A name is matched as a whole, whatever it holds: that is the point of
    reading the text with the names in hand. A name without `.` or `[` is
    skipped, because the blind split already reads it correctly and the empty
    name is one of those: it is spelled with no character of its own, and a
    candidate that consumes one dot would only repeat a path the split has.

    Each result is one optimistic reading of this level: the name the caller
    would append to its own location if that name were the one the path means,
    and the text left for the next level. The order of the names is the order of
    `names`; it is a traversal order, not a verdict. Only the caller's data and
    model can tell which reading the message meant, and this module never decides
    that.

    Args:
        text (str): Path text of the current level, the `.` in front of a name
            included
        names (tuple[str]): Names that may stand at this level

    Yields:
        tuple[str, str]: The name, and the text that follows it
    """
    for name in names:
        if '.' not in name and '[' not in name:
            continue
        head = '.' + name
        if text.startswith(head):
            yield name, text[len(head):]
