KEY_at = ' - at `$'
KEY_at_key_in = ' - at `key` in `$'
KEY_at_check = '- at `$'

# A body name closes right before the path separator, and the separator a
# name-carrying message reports a field at is always the plain one: a key
# separator belongs to an error about a dict key, which carries no name
KEY_at_wrapped = '`' + KEY_at


class _DictValueMarker:
    """
    Path component standing for a `[...]` dict value.

    The marker is not the string `...`: a field name may be that literal text,
    and `$...` is three empty field names, not a dict value. Only this marker
    becomes a `...` placeholder segment; any `...` written in the path is a
    name and is split as one.
    """
    __slots__ = ()

    def __repr__(self):
        return 'DICT_VALUE'


class _DictKeyMarker:
    """
    Path component standing for the `...key` dict key placeholder.

    msgspec names a rejected key in the message body, so the parser appends the
    placeholder itself. A field can be called `...key` as well, and that name is
    a plain segment: only this marker is the placeholder.
    """
    __slots__ = ()

    def __repr__(self):
        return 'DICT_KEY'


_DICT_VALUE = _DictValueMarker()
_DICT_KEY = _DictKeyMarker()


def _render_loc(loc):
    """
    Render a marked location as the segments a public `loc` holds.

    A marker is turned back into the text msgspec wrote, so the result is made of
    `int` / `str` only and can be JSON encoded. Rendering is the only place the
    text comes back: the walkers decide on the marker itself, which is what tells
    a placeholder from a field that is called `...` or `...key`.

    Every caller holds a location of its own, so the shape of `loc` is not
    checked: the parse layer always produces a tuple, and so does every walker
    that rewrites one.

    Args:
        loc (tuple): Location of `int` / `str` / marker segments

    Returns:
        tuple[int | str]: `loc` itself when it holds no marker, a rendered copy
            otherwise. The identity answers "does it hold a marker" as well, so
            a caller that needs both does not scan the location twice.
    """
    for part in loc:
        if part is _DICT_VALUE or part is _DICT_KEY:
            break
    else:
        # The common case is a location without a marker: it is already the
        # answer, and returning it as it is skips building a second tuple on
        # every error that has no dict entry in its path
        return loc
    return tuple(
        '...' if part is _DICT_VALUE else
        '...key' if part is _DICT_KEY else
        part
        for part in loc
    )


def _path_split_key(path):
    """
    Args:
        path (str): [...].RepairThreshold[0].value

    Yields:
        str | _DictValueMarker: ..., RepairThreshold[0].value
    """
    if '[...]' in path:
        for index, part in enumerate(path.split('[...]')):
            if index:
                yield _DICT_VALUE
            if part:
                yield part
    # no dict key
    else:
        yield path


def _path_split_index(path):
    """
    Args:
        path (str): RepairThreshold[0].value

    Yields:
        int | str:
    """
    prefix = ''
    while 1:
        field, sep, remain = path.partition('[')
        if not sep:
            break
        index, sep, remain = remain.partition(']')
        if not sep:
            break
        try:
            index = int(index)
            # [0]
            if prefix:
                yield prefix + field
                prefix = ''
            elif field:
                yield field
            yield index
            path = remain
        except ValueError:
            # Invalid index like: [abc], [[], []]
            # accumulate consecutive non-numeric brackets into prefix
            prefix += f'{field}[{index}]'
            path = remain

    # no list index — preserve unparseable bracket content as field name
    if prefix:
        yield prefix + path
    elif path:
        yield path


def _path_split_part(path):
    """
    Args:
        path (str): OpsiGeneral.RepairThreshold

    Yields:
        str:
    """
    parts = path.split('.')
    length = len(parts)
    if length == 1:
        yield path
        return

    i = 0
    for part in parts:
        if part:
            yield part
        elif 0 < i < length:
            # Middle or trailing empty means an empty field name
            # (rename=""). Leading empties (i==0) are artifacts from
            # the root-marker separator and are intentionally skipped.
            yield ''
        i += 1


def _path_split(path):
    """
    Args:
        path (str): Note that $. and $ should be removed before input
            OpsiGeneral.RepairThreshold
            [...].RepairThreshold[0].value

    Yields:
        int | str | _DictValueMarker:
    """
    for field_index_key in _path_split_key(path):
        if field_index_key is _DICT_VALUE:
            # The marker is the placeholder, and it stays one: a caller that
            # needs the text renders it, a caller that walks decides on it
            yield _DICT_VALUE
            continue
        for field_index in _path_split_index(field_index_key):
            if type(field_index) is int:
                yield field_index
                continue
            yield from _path_split_part(field_index)


def get_error_path(error):
    """
    Args:
        error (str):

    Returns:
        tuple[Union[int, str], ...]:
    """
    return _render_loc(_get_error_path_marked(error))


def _split_body_name(body):
    """
    Split a message body into its wrapped name and the path that follows it

    msgspec writes the name of a missing or an unknown field between backticks,
    and the closing backtick is followed by the path separator or ends the
    message. The name may spell the separator itself, so the text before a
    separator is only the name when it is wrapped: a name holding
    `` - at `$ `` would otherwise be cut in two and its tail read as a path.

    The common case costs one `partition`: a name that does not hold a backtick
    right before the separator leaves the wrapped name in front of the first
    one. Such a backtick is the closing one itself, so a name that does hold one
    is settled by looking for the closing pattern instead of walking the text.

    Only the plain separator closes a name. A name-carrying message reports a
    field of an object, and msgspec spells that path at the plain separator: the
    key separator belongs to an error about a dict key, which carries no name.

    A body that carries no wrapping at all is split at the separator, so the
    caller always gets a name and a path and never has to look for either.

    Args:
        body (str): Message text after the `Object missing ...` / `Object
            contains ...` prefix

    Returns:
        tuple[str, str]: (name, path text) with the name unwrapped and the
            separator removed, the path text being '' when the message carries
            no path
    """
    left, sep, right = body.partition(KEY_at)
    if not body.startswith('`'):
        # No wrapping: a message this package did not write, and the name is
        # what stands before the path separator
        return left, right
    if sep and len(left) >= 2 and left.endswith('`'):
        # The name does not spell the separator, so the first split already
        # leaves the wrapped name in front of it
        return left[1:-1], right
    # The name spells the separator, so the split above settles nothing: the
    # closing backtick is the first one the separator follows
    close = body.find(KEY_at_wrapped, 1)
    if close >= 0:
        return body[1:close], body[close + len(KEY_at_wrapped):]
    if len(body) >= 2 and body.endswith('`'):
        # A whole body wrapped, no path after it
        return body[1:-1], ''
    # No closing backtick either: a message this package did not write
    return left, right


def _get_error_path_marked(error):
    """
    Parse the path of an error message, keeping the placeholders apart.

    The segments are the same `_path_split()` produces, except that a dict value
    and a dict key placeholder are the markers instead of the text `...` /
    `...key`. A field that is named `...` or `...key` is written into the message
    body by msgspec, so it comes back as a plain segment and can not be confused
    with a placeholder by a walker again.

    The markers are internal: `get_error_path()` renders them back to text for a
    caller, and so does the `loc` of an `ErrorInfo` the package hands out.

    Args:
        error (str): The message

    Returns:
        tuple[int | str | object]: Location, placeholders as markers
    """
    # Object contains unknown field `RepairThresho` ld1` - at `$.opsi`
    # Object missing required field `id`
    names_field = error.startswith('Object missing required field ') \
        or error.startswith('Object contains unknown field ')
    if names_field:
        # The name is written between backticks, and the wrapping is what
        # delimits it; the text after it is the path the field is reported at
        field, error = _split_body_name(error[30:])
        if not error:
            # No path suffix: the field name is the entire path
            return (field,)
        is_dict_key = False
    else:
        field = ''
        # Expected `MyCustomClass`, got `str` - at `$.custom_field`
        # check KEY_at first, because this is the most common error
        _, sep, right = error.partition(KEY_at)
        if sep:
            error = right
            is_dict_key = False
        else:
            # When having invalid dict key, we define a new special path "...key"
            # Expected `str`, got `int` - at `key` in `$.member_map`
            # will be parsed as ('member_map', '...key')
            _, sep, right = error.partition(KEY_at_key_in)
            if sep:
                error = right
                is_dict_key = True
            else:
                # no path
                return ()

    if error.endswith('`'):
        error = error[:-1]
    # Strip the leading dot that connects the root marker `$` to the
    # first component — BUT only when it's followed by a real field name.
    # `$.foo` → `foo`, but `$.` / `$..` / `$.[0]` keep the dot because
    # it IS the first component's separator for an empty field.
    # if error.startswith('.') and len(error) > 1 and error[1] not in ('.', '['):
    #     error = error[1:]
    if error.startswith('.'):
        right = error[1:]
        if right and not right.startswith(('.', '[')):
            error = right

    # pydantic style that tells you ('custom_field', 'id') is missing
    if names_field:
        # The name is the trailing segment whatever it spells, an empty name
        # included: it is written by the wrapper, not read from the text
        return tuple(_path_split(error)) + (field,)
    if is_dict_key:
        path = list(_path_split(error))
        path.append(_DICT_KEY)
        return tuple(path)
    return tuple(_path_split(error))
