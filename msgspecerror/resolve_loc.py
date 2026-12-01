"""
Read the names a path text can spell at its start

msgspec writes a field into a path by its encode name, and an encode name may
hold the characters the path uses as syntax: `item.name` is one name that looks
like two segments, `[...]` is one name that looks like a dict placeholder. The
blind split reads the text without a model, so it cuts such a name apart.

This module answers one question: given the path text of the current level and
the names that may stand there, which of them does the text spell? `iter_sub_loc()`
reads the text only:

- it never imports a model, a typehint or the data
- it never decides which reading is the right one

A caller that wants a segment the blind split can not produce asks here, gets
every name the text starts with together with the text left after it, and tries
them against the data it holds. The caller walks one level at a time, so it keeps
the location it has read itself: this module is told the current level only, and
never has to know how the levels before it were spelled. What is left after a
name is the text of the levels below, and it is split the way a whole path is.

`read_alias_name()` is that asking, done for a caller that holds the model of the
level: it collects the names the model declares, reads the text against them, and
hands back the one reading the data confirms.

`read_level()` is one level of a walk. It answers a level the data holds no entry
for with the name the text spells, and leaves every other level as the split made
it. A level where the split segment is an entry and a declared name the text
spells is one as well is answered with `_PATH_AMBIGUOUS`: two candidates stand,
and nothing in the text says which one msgspec wrote. It judges no value: a value
that fails validation says the model could not read it, not that the input meant
the other name, so no value ever decides which candidate is the right one.

The two sentinels a caller compares against live here, so that the module that
answers a level and the walks that read the answer share one object each.
"""
from typing import Union

from .parse_model import get_field_names
from .parse_path import _path_split
from .parse_type import is_struct_like, origin_args, unwrap_typehint


# The two answers that are not a location. A caller that gets one of them hands
# back the path the split made, with nothing confirmed, and writes nothing.

# The location contradicts the model: no write based on such a location can be
# trusted. It is not the NODEFAULT answer of a path that merely stops, which
# still holds a location the message accounts for.
_LOCATION_CONFLICT = object()

# A level holds the split segment and, at once, a declared name the text spells:
# two candidates stand, and nothing in the text says which one msgspec wrote.
_PATH_AMBIGUOUS = object()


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
        tuple[str, str]: The name, and the text of the level below, read as the
            text after the name
    """
    for name in names:
        if '.' not in name and '[' not in name:
            continue
        head = '.' + name
        if text.startswith(head):
            yield name, text[len(head):]


def read_alias_name(text, model_origin, model_args, obj, by_attribute=False):
    """
    Ask the path text which declared field name it spells at one level

    msgspec writes a field into a path by its encode name, whole, so a name that
    holds `.` or `[` is written as text that reads like structure and the blind
    split cuts it apart. The text of the level is asked instead: every name the
    model declares is matched against it as a whole name, and the data says which
    of them is an entry the level reads through.

    A path names no member of a union, so every member that is read by name
    contributes its fields. The data then settles the level, because a name it
    holds no entry for is not what the message meant: that field would be
    reported as missing, not as this error.

    Args:
        text (str): Path text of the current level, the `.` in front of a name
            included
        model_origin (Any): Origin of the typehint of the level
        model_args (tuple | None): Args of that typehint, None for a bare type
        obj (Any): Raw data at the level
        by_attribute (bool): False by default, the level is read by key. True for
            a source object, whose fields are read by attribute name

    Returns:
        tuple[str, str] | None: The name the text spells and the text of the
            levels below it, or None when the text spells no declared name, or
            several the data holds at once. A path is text: nothing in it says
            which of two names msgspec wrote, and picking one would be a guess
    """
    if model_origin is Union:
        sources = []
        pending = list(model_args or ())
        while pending:
            member_origin, member_args = origin_args(unwrap_typehint(pending.pop(0)))
            if member_origin is Union:
                # An `Annotated` union keeps its members nested
                pending[:0] = member_args
                continue
            member_kind = is_struct_like(member_origin, unwrap=False)
            if member_kind:
                sources.append((member_origin, member_kind))
    else:
        model_kind = is_struct_like(model_origin, unwrap=False)
        if not model_kind:
            return None
        sources = [(model_origin, model_kind)]
    names = []
    for source_origin, source_kind in sources:
        try:
            names.extend(get_field_names(
                source_origin, known_struct_type=source_kind, unwrap=False))
        except AttributeError:
            pass
    if not names:
        return None
    # One name may be declared by several members, and a name read twice is not
    # two readings
    names = dict.fromkeys(names)
    if by_attribute:
        readings = [reading for reading in iter_sub_loc(text, names) if hasattr(obj, reading[0])]
    else:
        readings = [reading for reading in iter_sub_loc(text, names) if reading[0] in obj]
    if len(readings) != 1:
        return None
    return readings[0]


def read_level(text, part, obj, model_origin, model_args, by_attribute=False):
    """
    Walk one level of a location and answer where it lands

    The levels below are answered as segments, already split, so a caller holds
    no path text at all: it appends what this returns and walks on.

    A level the data holds no entry for is where a cut name shows, and the name
    the text spells is the whole answer there. A level that holds the split
    segment and, at once, a declared name the text spells is `_PATH_AMBIGUOUS`:
    both readings fit the text, and nothing in it says which one msgspec wrote.

    No value is judged here. A value that fails validation only says the model
    could not read it, not that the input meant the other name, and a repair that
    moved a value to the other name would be writing where the input never
    pointed.

    Args:
        text (str): Path text of the current level, the `.` in front of a name
            included
        part (int | str | object): Segment the blind split produced
        obj (Any): Raw data at the level
        model_origin (Any): Origin of the typehint of the level
        model_args (tuple | None): Args of that typehint, None for a bare type
        by_attribute (bool): False by default, the level is read by key. True for
            a source object, whose fields are read by attribute name

    Returns:
        tuple[str, tuple] | object | None: The name the text spells and the
            segments of the levels below it, `_PATH_AMBIGUOUS` when the level
            holds both candidates, or None when the level is walked as the split
            made it
    """
    if type(part) is not str or not text:
        return None
    reading = read_alias_name(text, model_origin, model_args, obj, by_attribute)
    if reading is None:
        return None
    name, below = reading
    if name == part:
        # The split already read this name whole, so the text spells one name
        # and the segment is it: there is nothing to splice and nothing to
        # choose between
        return None
    # The split segment is an entry of the level and a declared name the text
    # spells is one as well: two candidates stand for the name msgspec wrote
    if by_attribute:
        if hasattr(obj, part):
            return _PATH_AMBIGUOUS
    elif part in obj:
        return _PATH_AMBIGUOUS
    return name, tuple(_path_split(below))
