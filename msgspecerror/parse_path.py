KEY_at = ' - at `$'
KEY_at_key_in = ' - at `key` in `$'
KEY_at_check = '- at `$'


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
    if error.startswith('Object missing required field ') or error.startswith('Object contains unknown field '):
        left, sep, right = error[30:].partition(KEY_at)
        if sep:
            field = left
            error = right
            if len(field) >= 2 and field.startswith('`') and field.endswith('`'):
                field = field[1:-1]
        else:
            # No path suffix: the field name is the entire path
            field = left
            if len(field) >= 2 and field.startswith('`') and field.endswith('`'):
                field = field[1:-1]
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
    if field:
        path = list(_path_split(error))
        path.append(field)
        return tuple(path)
    elif is_dict_key:
        path = list(_path_split(error))
        path.append(_DICT_KEY)
        return tuple(path)
    else:
        return tuple(_path_split(error))
