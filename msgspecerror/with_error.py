"""
The `*_with_error` and `*_with_error_detail` families.

Both families report the first error instead of raising, and neither repairs
anything. They differ in what the error carries:

- `*_with_error` returns the ErrorInfo exactly as msgspec reported it, so a
  dict entry keeps the `...` / `...key` placeholder.
- `*_with_error_detail` walks the raw data to replace the placeholder with the
  real key and collects the offending value, returning an ErrorInfoDetail.

The repair family (`*_with_default`) lives in `repair.py`. The two modules
share only the low level walkers of `repair.py`, which are imported here; this
module is never imported by `repair.py`.
"""
from typing import Any, Tuple, Type, TypeVar, Union, overload

from msgspec import NODEFAULT, UNSET, DecodeError, ValidationError, convert
from msgspec.json import Decoder as JsonDecoder, decode as decode_json
from msgspec.msgpack import Decoder as MsgpackDecoder, decode as decode_msgpack

from .const import DECODE_ERRORS, MSG_RAW_FROM_MEMORY, T_NODEFAULT, ErrorType, T_json_data, T_msgpack_data
from .locate import (
    _can_read_field, _find_failing_dict_key, _find_failing_dict_value, _get_index_model, _is_mapping, _is_sequence,
    _validate_entry
)
from .parse_decoder import _type_error, get_decoder_model, is_model_supported, probe_model
from .parse_error import (
    _MISSING_FIELD, _UNKNOWN_FIELD, ErrorInfo, ErrorInfoDetail, _parse_msgspec_error_with_path, _render_error,
    is_invalid_utf8_decode_error, parse_msgspec_error
)
from .parse_model import get_field_typehint, has_field, is_arraylike
from .parse_msgpack import fixup_msgpack_unicode_slow
from .parse_path import _DICT_KEY, _DICT_VALUE, _parse_error_path, _peel_text, _render_loc
from .parse_type import is_struct_like, origin_args, unwrap_typehint
from .repair import _resolve_union_member
from .resolve_loc import _LOCATION_CONFLICT, _PATH_AMBIGUOUS, read_level

T = TypeVar('T')

# Return of the *_with_error families: exactly one element is NODEFAULT, the
# object is the model instance on success and the error is set on failure
T_error_result = Tuple[Union[T, T_NODEFAULT], Union[ErrorInfo, T_NODEFAULT]]
T_detail_result = Tuple[Union[T, T_NODEFAULT], Union[ErrorInfoDetail, T_NODEFAULT]]

# Model origins that are decoded from an array, an int path segment addresses
# their items by position. `origin_args()` resolves the abstract sequence
# aliases (`Sequence`, `Collection`, ...) to these concrete types.
_ARRAY_ORIGINS = frozenset({list, tuple, set, frozenset})


# A value the walk did reach, but had nothing to collect. It is a private object
# on purpose: `UNSET` and `NODEFAULT` are values a caller can put in the data, so
# either one would make "there is no value" and "the value is that sentinel"
# impossible to tell apart.
_NO_VALUE = object()


def _missing_value(tail, keys, error_type=None):
    """
    Result of a path that can not be walked any deeper.

    The remaining segments are kept when they are literal, so the caller still
    gets a complete location. A remaining placeholder can not be resolved.

    Args:
        tail (list): The segment that could not be walked and every segment
            after it
        keys (list): Segments resolved so far
        error_type (ErrorType): Error type, used only to tell whether the message
            accounts for a path that stops short. Defaults to None, read as "no
            such name"

    Returns:
        tuple[list, Any, bool] | NODEFAULT: (keys, `_NO_VALUE`, resolved) when
            the tail is literal but holds no value, or the NODEFAULT sentinel
            when the tail still holds a placeholder. `resolved` says whether the
            stop is one the message itself accounts for: a missing field is
            reported by where it should have been, so a literal tail there is
            the location. Any other error is about a value msgspec did read, so
            a path that stops short did not reach it.
    """
    for part in tail:
        # A placeholder the walk could not resolve is no location either: the
        # caller would read the marker as a key. A tail that is not made of
        # positions and names is no location either: handing it back would
        # describe a path that never existed
        if part is _DICT_VALUE or part is _DICT_KEY:
            return NODEFAULT
        part_type = type(part)
        if part_type is not int and part_type is not str:
            return NODEFAULT
    # A missing field is reported by where it should have been, so a literal
    # tail is its location. An unknown field is reported by a key msgspec did
    # read, so a walk that can not find that key is contradicting the message:
    # nothing is confirmed there.
    names_the_field = error_type is _MISSING_FIELD
    return keys + list(tail), _NO_VALUE, names_the_field


def _load_loc(loc, error_type):
    """
    Turn a location a caller built by hand into one the walk can read.

    `resolve_error()` is the only entry that takes an `ErrorInfo` this package
    did not build, so a caller's location is the only one whose text has to be
    read: a list is the same path as a tuple, a value that is not a tuple of
    positions, names and placeholders is no path at all, and a segment spelled
    `...` / `...key` is msgspec's placeholder.

    The text can not tell a placeholder from a field named `...`, so the error
    type decides for the one case msgspec makes unambiguous: a missing field and
    an unknown field are reported by naming the field, and the trailing segment
    of such a message is that name whatever it spells. A marker found on the way
    answers it better than any text can: a marker is only ever written by the
    parse layer, which converts every placeholder, so the text around it is a
    name and the location is handed back as it is.

    A location the parse layer wrote already holds the markers and never reaches
    this, which is why `...` inside one is a field that is named `...`.

    Every segment is judged in one pass, so a location without a placeholder
    costs one loop over itself.

    Args:
        loc (Any): The location to read
        error_type (ErrorType): Type of the error the location belongs to

    Returns:
        tuple | None: The location with its placeholders marked, or None when the
            value can not be delivered as a path
    """
    if type(loc) is list:
        loc = tuple(loc)
    elif type(loc) is not tuple:
        # A `str` would be read character by character, a scalar is no path
        return None
    # A missing field and an unknown field are reported by naming the field, so
    # the trailing segment of such a message is that name, whatever it spells
    names_the_field = error_type is _MISSING_FIELD or error_type is _UNKNOWN_FIELD
    last = len(loc) - 1
    has_marker = False
    marked = None
    for index, part in enumerate(loc):
        if part is _DICT_VALUE or part is _DICT_KEY:
            # A marker says the parse layer wrote the location, and that layer
            # converts every placeholder: the text here is a name, not a
            # placeholder, so nothing in this location is converted
            has_marker = True
            continue
        part_type = type(part)
        # `part_type is int` is False for bool, which is not an index
        if part_type is not str:
            if part_type is int:
                continue
            return None
        if has_marker:
            continue
        if part == '...':
            replacement = _DICT_VALUE
        elif part == '...key':
            replacement = _DICT_KEY
        else:
            continue
        if index == last and names_the_field:
            # The trailing segment of such a message is the name itself
            continue
        if marked is None:
            marked = list(loc)
        marked[index] = replacement
    if has_marker or marked is None:
        return loc
    return tuple(marked)


def _copy_with_loc(error, loc):
    """
    Copy an error, reporting `loc` instead of the location it carries.

    The kind is kept: a detail promises `error_value` and the two flags, and
    dropping them would turn "a walk already established this" into "nobody
    knows". A plain error copies its three fields. The caller's own object is
    never rewritten, so it can be handed to another call with its location.

    Args:
        error (ErrorInfo): The error to copy
        loc (tuple): The location the copy reports

    Returns:
        ErrorInfo: A copy of `error` of the same kind, reporting `loc`
    """
    if isinstance(error, ErrorInfoDetail):
        return ErrorInfoDetail(
            msg=error.msg, type=error.type, loc=loc, ctx=error.ctx,
            error_value=error.error_value, loc_resolved=error.loc_resolved,
            error_value_resolved=error.error_value_resolved)
    return ErrorInfo(msg=error.msg, type=error.type, loc=loc, ctx=error.ctx)


def _unresolved_detail(error, loc):
    """
    Build the detail of an error whose location was not walked.

    Only the failure path calls this, so a call that validates pays nothing for
    it. The location is taken as it comes: a walker hands over the segments it
    resolved, and the entry that accepts a caller's error hands over `()` when
    the value it got was no path at all. Neither shape is checked here, the
    caller already answered for it.

    The detail is a delivered value, so its location is rendered here: the
    markers of the parse layer are internal and never leave the package.

    Args:
        error (ErrorInfo): The parsed error, its `msg` / `type` / `ctx` are copied
        loc (tuple): The location the walk could not finish. A segment may be the
            marker the walk did not consume, and an empty tuple says there is no
            path at all

    Returns:
        ErrorInfoDetail: The location as it can be handed back, and
            `error_value` unset. An `ErrorInfoDetail` that was handed in keeps its
            own `loc_resolved`, because that flag belongs to the walk that
            produced it and this one could not confirm or deny it. Any other
            error is answered with False: this call did not walk its location,
            so the location is only the path the message spelled. Whether that
            path happens to hold a placeholder says nothing about it.
    """
    rendered = _render_loc(loc)
    if isinstance(error, ErrorInfoDetail):
        # The flag belongs to the walk that produced this detail
        loc_resolved = error.loc_resolved
    else:
        # No walk reached this location. A name spelled with `.` or `[` is cut
        # into segments that address nothing, and the cut ones look as concrete
        # as a walked location does, so the text can not answer for this
        loc_resolved = False
    return ErrorInfoDetail(
        msg=error.msg, type=error.type, loc=rendered, ctx=error.ctx,
        loc_resolved=loc_resolved)


def _resolve_loc(loc, data, model, options, error_type=None, text=''):
    """
    Resolve the placeholders of an error location against the raw data.

    The walk goes one level at a time, and each level answers for itself: a
    segment that does not land is judged right there, with the path text of that
    level and the names its model declares. Nothing is held over to a later
    iteration, and nothing is validated a second time: a name the text spells is
    either an entry the model reads through, or it is dropped.

    Args:
        loc (tuple): Error location, a dict placeholder is a marker
        data (Any): Raw data that failed validation
        model: Type that was being converted into
        options (dict): Extra keyword arguments for `convert`, the same ones the
            call that failed used
        error_type (ErrorType): Error type, used only to tell whether a path that
            stops short is one the message accounts for. Defaults to None, read
            as "no such name"
        text (str): The path text the location was split from, handed over by the
            parse that produced it. A field name may spell the path syntax, so a
            name that was cut in two can only be read from the text, and reading
            it needs no second parse of the message. Defaults to '', read as "no
            text to read": the location is then walked exactly as it was parsed

    Returns:
        tuple[list, Any, bool] | NODEFAULT | object: (keys, value, resolved)
            with every placeholder replaced by the real key, the NODEFAULT
            sentinel when a placeholder can not be resolved, `_LOCATION_CONFLICT`
            when the location contradicts the model, or `_PATH_AMBIGUOUS` when
            the path text has two readings and nothing says which one msgspec
            wrote. The value is `_NO_VALUE` when the path reached an entry that
            holds no value, and `resolved` says whether the walk reached the end.
    """
    keys = []
    obj = data
    value = data
    parts = list(loc)
    # A missing field and an unknown field are reported by naming the field, so
    # the trailing segment of such a message is that name, whatever it spells.
    # The error type is the same for every level, so it is read once here
    named_in_the_body = error_type is _MISSING_FIELD or error_type is _UNKNOWN_FIELD
    unknown_field = error_type is _UNKNOWN_FIELD
    # The segments that are in the location but not in the text: a missing field
    # and an unknown field are named in the message body, and a dict key is
    # named outside the path. A reading rebuilds the levels below from the text,
    # so those segments stay after the ones the text spells
    if named_in_the_body:
        tail = tuple(loc[-1:])
    elif loc and loc[-1] is _DICT_KEY:
        tail = (_DICT_KEY,)
    else:
        tail = ()

    while parts:
        part = parts.pop(0)
        is_last = not parts
        model = unwrap_typehint(model)
        origin, args = origin_args(model)
        # A name that holds `.` or `[` is written into the path whole, so the
        # split read it as structure. A segment this level holds no entry for is
        # where that shows: the text says which declared name it spelled, and the
        # walk goes on with the name and the segments of the levels below it. A
        # segment a missing or an unknown field error names is spelled in the
        # message body instead, so the text does not spell it
        reading = None
        if not (is_last and named_in_the_body):
            by_attribute = not _is_mapping(obj)
            if not by_attribute or options.get('from_attributes'):
                reading = read_level(text, part, obj, origin, args, by_attribute=by_attribute)
        if reading is _PATH_AMBIGUOUS:
            # Both readings fit the text, so the segment on its own is not what
            # msgspec wrote. Nothing below can settle which one it was, so the
            # walk stops here instead of confirming a location it guessed
            return reading
        if reading is not None:
            # The name is this segment, so it is consumed by this round. What
            # follows it is the levels the text spells below, and a segment the
            # message writes outside the path stays the trailing segment it is
            name, segments = reading
            parts[:] = [*segments, *tail]
            part = name
            is_last = not parts
        # The kind of the model the segment is read against, named after the
        # union is settled: a member brings its kind back, a union of its own
        # knows none
        model_kind = None

        member = None
        if origin is Union:
            # The path segment tells which member of the union msgspec followed,
            # the kind comes back with the member that matched
            member = _resolve_union_member(args, part, obj)
            if member is not NODEFAULT:
                model, model_kind = member
                model = unwrap_typehint(model)
                origin, args = origin_args(model)
        if model_kind is None and origin is not Union:
            model_kind = is_struct_like(origin, unwrap=False)

        # 1. No member of the union reads the segment
        if member is NODEFAULT:
            return NODEFAULT

        # 2. A dict value, msgspec reports it as `...`
        elif part is _DICT_VALUE:
            # A placeholder needs a dict model with a key and a value type
            if not _is_mapping(obj) or not args or len(args) < 2:
                return NODEFAULT
            key = _find_failing_dict_value(obj, args[1], options)
            if key is NODEFAULT:
                return NODEFAULT
            keys.append(key)
            obj = value = obj[key]
            model = args[1]
            text = _peel_text(text, part)
            continue

        # 3. A dict key, msgspec reports it as `...key`, always the last one
        elif part is _DICT_KEY:
            if not is_last or not _is_mapping(obj) or not args:
                return NODEFAULT
            key = _find_failing_dict_key(obj, args[0], options)
            if key is NODEFAULT:
                return NODEFAULT
            keys.append(key)
            # The offending value is the key itself, not the value under it
            return keys, key, True

        # 4. A list / tuple item
        elif type(part) is int:
            if part < 0:
                # msgspec reports a position, never a negative index: a
                # negative segment would silently address the last item
                return NODEFAULT
            if not _is_sequence(obj):
                # msgspec decodes an array to a list, anything else means the
                # location, the data and the model disagree. A dict and a str
                # can be indexed too, and would silently give a wrong item.
                return NODEFAULT
            if origin not in _ARRAY_ORIGINS \
                    and not is_arraylike(origin, known_struct_type=model_kind, unwrap=False):
                # An index only addresses a sequence or an array-decoded model.
                # The data alone is not enough: a dict model with list data
                # would hand back an item the model never looked at.
                return NODEFAULT
            try:
                child = obj[part]
            except (IndexError, KeyError, TypeError):
                return _missing_value([part, *parts], keys, error_type)
            keys.append(part)
            obj = value = child
            model = _get_index_model(origin, args, part, known_struct_type=model_kind)
            text = _peel_text(text, part)
            continue

        # 5. A field of a model
        elif model_kind:
            if type(part) is not str:
                # A field is addressed by its name. A bool would even find the
                # key `1` of a dict, every other type is not a name
                return NODEFAULT
            if is_arraylike(origin, known_struct_type=model_kind, unwrap=False):
                # An `array_like` struct and a NamedTuple are decoded from an
                # array, msgspec reports a position for them and never a name.
                # A name here is a mismatch, even if the data happens to be a
                # dict that holds that key.
                return NODEFAULT
            if is_last and unknown_field and has_field(
                    origin, part, known_struct_type=model_kind, unwrap=False):
                # A field name is declared by the origin class, the type
                # arguments of an alias change no name. msgspec reports an
                # unknown field by the key it could not read, and a key the
                # model declares can never be that key, so the message and the
                # model disagree: the path was built from the key text (a
                # payload key may hold ` - at `$...`) rather than reported by
                # msgspec. Nothing here is a location to point a caller at.
                return _LOCATION_CONFLICT
            # An object model is read from a mapping, or from the attributes of
            # a source object when the failed call used `from_attributes=True`
            if _is_mapping(obj):
                try:
                    # Membership decides, not the lookup: a `defaultdict`
                    # fabricates the value of a missing key, while msgspec still
                    # reports the field as missing
                    if part not in obj:
                        return _missing_value([part, *parts], keys, error_type)
                    child = obj[part]
                except (KeyError, TypeError):
                    # e.g. a field missing from the data
                    return _missing_value([part, *parts], keys, error_type)
            elif options.get('from_attributes'):
                if not _can_read_field(obj, part):
                    # msgspec does not read a field of this value: it decodes it,
                    # or it refuses the field read itself. `getattr` may still
                    # answer (`abc.upper` is a method), and that answer is no
                    # evidence that the message names this field
                    return NODEFAULT
                try:
                    child = getattr(obj, part)
                except (AttributeError, TypeError):
                    # e.g. a field missing from the source object
                    return _missing_value([part, *parts], keys, error_type)
            else:
                # The model is read by name, but msgspec does not read the data
                # that way: it is neither a mapping nor a source object, so no
                # name can address it. That is the location, the data and the
                # model disagreeing, not a field the data happens to be missing
                return NODEFAULT
            keys.append(part)
            obj = value = child
            if not is_last:
                try:
                    model = get_field_typehint(model, part, known_struct_type=model_kind)
                except AttributeError:
                    return NODEFAULT
            text = _peel_text(text, part)
            continue

        # 6. The path does not match the model
        return NODEFAULT

    return keys, value, True


def resolve_error(error, data, model_or_decoder, **kwargs):
    """
    Resolve the dict keys that msgspec leaves as `...` in an error location.

    msgspec reports a failed dict entry as `$[...]`, parse_msgspec_error()
    keeps the placeholder in `loc`. This function walks the raw data with the
    same model that was being converted and replaces every placeholder with
    the actual key, collecting the offending value on the way.

    It is read-only: `data` and `error` are never modified, and no exception is
    raised for a location that doesn't match the data / model. A model or an
    option msgspec can not use is not a location question: that is a `TypeError`
    here, like in every other entry of this package.

    Read-only does not mean side effect free. To find which entry failed, the
    entries around the error are validated again, so any user code the
    validation runs (a `dec_hook`, a `Struct.__post_init__`) runs again as
    well, and its side effects happen a second time. The count is linear in the
    object and about twice the instances a passing call builds; this can not be
    avoided while the search judges entries with the caller's own rules.

    Args:
        error (ErrorInfo | ValidationError | str): Error to resolve. An
            ErrorInfo is used as it is, anything else is parsed with
            parse_msgspec_error() first. An ErrorInfoDetail that is already
            resolved (`loc_resolved` and `error_value_resolved` both True) is
            returned unchanged.
        data (Any): The raw value that failed validation, e.g. the decoded
            yaml / json / msgpack object. It must be the data before
            validation, not the converted model instance. An object is read
            from any `Mapping` (a dict subclass, a `UserDict`, a `ChainMap`,
            a read-only mapping), an array from a list or a tuple, which is
            what msgspec itself accepts.
        model_or_decoder: The type that was being converted into, or a
            msgspec.json.Decoder / msgspec.msgpack.Decoder to take `.type`,
            `.strict` and `.dec_hook` from. A decoder is never used to decode
            anything here, its options only describe how the data was
            validated, so the key search sees the same rules.
        **kwargs: Options of the equivalent `msgspec.convert` call, they
            override the decoder ones. Pass whatever the failing call passed,
            e.g. `strict=False`: validation rules decide which entry fails, so
            a key searched with other rules can point at the wrong entry.

    Raises:
        TypeError: if `model_or_decoder` is a model or the options are an
            argument msgspec refuses (`Type '...' is not supported`,
            `dec_hook must be callable`). It is raised as msgspec raises it,
            before anything is walked, so a caller never reads "the location
            was not confirmed" out of a call whose model was never usable.

    Returns:
        ErrorInfoDetail: `loc` with every `...` / `...key` replaced by the real
            key, `msg` / `type` / `ctx` unchanged, `error_value` holding the
            offending value, and the two flags describing what was achieved:
            `loc_resolved` is True when the walk reached the end of the path and
            the location is therefore the place the error is, not just the path
            the message spelled. It is not a check for placeholder text: a dict
            key named `...` is a real key and such a location reports True,
            while a location with no placeholder in it reports False when no
            walk confirmed it. `error_value_resolved` is True when a value was
            collected. `error_value` is `UNSET` when there is none, so read the
            flag rather than comparing the value: the data itself can hold
            `UNSET`. A `loc` that does not match the data, or that stops short
            of the end, is answered with `loc_resolved` False; the one exception
            is an error that already came out of a walk, whose flag is kept
            because that walk knows about its location and this one could not
            confirm or deny it.

            The flag is what the walk established, not a claim that msgspec
            meant that entry. The path is split without the model, so a field
            name that holds `.` or `[` is cut in two; the walk reads such a name
            back from the path text, which comes from the parse of the message
            this call makes, or from `error.msg` when an `ErrorInfo` is handed
            over. That text is used only when it spells the location handed
            over: a hand-built location and a message may describe different
            paths, and the walk then follows the location alone.

    Examples:
        class ItemInfo(Struct):
            amount: int = 0
        class Inventory(Struct):
            items: Dict[str, ItemInfo] = {}
        data = {'items': {'apple': {'amount': 'ABC'}}}
        try:
            convert(data, type=Inventory)
        except ValidationError as e:
            error = parse_msgspec_error(e)
            print(error.loc)
            # ('items', '...', 'amount')
            detail = resolve_error(error, data, Inventory)
            print(detail.loc)
            # ('items', 'apple', 'amount')
            print(detail.error_value)
            # ABC
    """
    # The model and the options are part of the call, not of the data. A model
    # msgspec can not use is a caller bug in every entry, so it is raised here
    # before the early answers: a caller must not read "this error was already
    # resolved" from a call whose model was never usable. A decoder was built
    # from a model msgspec accepted, so only a typehint is asked.
    decoder, model, options = get_decoder_model(model_or_decoder, options=kwargs)
    if decoder is None:
        refusal = probe_model(model, options)
        if refusal is not None:
            raise refusal

    if isinstance(error, ErrorInfoDetail) and error.loc_resolved and error.error_value_resolved:
        # Fully resolved, walking again can not add anything. It is still a
        # value that leaves the package, so a caller-built detail is rendered
        # like one of ours; ours hold no marker and come back as they are.
        return _render_error(error)

    if isinstance(error, ErrorInfo):
        # The error is the caller's: an internal caller passes what the parse
        # layer returned, a caller of this function may have built it by hand.
        # Everything the walk needs is settled here, once, so the error it walks
        # always holds a tuple location with the placeholders marked. This is the
        # only entry that accepts an `ErrorInfo` it did not build itself.
        loc = _load_loc(error.loc, error.type)
        if loc is None:
            # No path to walk, and none to hand back either
            return _unresolved_detail(error, ())
        if loc is not error.loc:
            # The caller's error is never rewritten, and the walk reports from
            # the error it is given
            error = _copy_with_loc(error, loc)
        # The caller's error carries no path text, so the message is read here
        # for it: this entry is the one that accepts an error it did not build,
        # and a name that spells the path syntax can only be read from the text.
        # The text is used only when the message spells the very location that
        # was handed over: a hand-built location and a message can describe
        # different paths, and reading a name out of a text that belongs to
        # another path would point at an entry msgspec never named.
        text = ''
        if type(error.msg) is str and error.msg:
            parsed, text = _parse_error_path(error.msg)
            if parsed != loc:
                text = ''
    else:
        # Anything that is not an error is text from msgspec, and the parse
        # layer hands back a location that is a tuple and already marked,
        # together with the path text it was split from
        error, text = _parse_msgspec_error_with_path(error)

    return _resolve_error_with(error, data, model, options, text)


def _resolve_error_with(error, data, model, options, text=''):
    """
    Walk a location against a model whose rules are already resolved.

    Only the internal callers use this, and they settle the location before the
    call: `error.loc` is a tuple that already holds the markers of the parse
    layer. `resolve_error()` is the entry that normalizes a caller's error, so
    nothing here checks the location again.

    Args:
        error (ErrorInfo): The parsed error, its `loc` is a marked tuple
        data (Any): The data that was being validated
        model (Any): The target type, a decoder is already resolved to `.type`
        options (dict): Options of the equivalent `msgspec.convert` call
        text (str): The path text `loc` was split from, as the parse handed it
            over. Defaults to '', read as "the location was not parsed from a
            text this call holds": the walk then has no text to read a name from

    Returns:
        ErrorInfoDetail: The same result `resolve_error()` reports
    """
    loc = error.loc
    if error.type is ErrorType.INPUT_REJECTED:
        # A verdict about the call does not locate anything: it may or may not be
        # a root error, and the whole data is not the offending value
        return ErrorInfoDetail(
            msg=error.msg, type=error.type, loc=_render_loc(loc), ctx=error.ctx, loc_resolved=False)
    # No blanket handler here: a loc that does not match the data / model is
    # answered with NODEFAULT at every step of the walk, and anything else that
    # escapes is a bug of ours. Swallowing it would hide that bug from the
    # tests instead of reporting it.
    resolved = _resolve_loc(loc, data, model, options, error_type=error.type, text=text)

    if resolved is NODEFAULT:
        # The location is already marked, the failure path does not derive it
        # from the message again
        return _unresolved_detail(error, loc)
    if resolved is _LOCATION_CONFLICT or resolved is _PATH_AMBIGUOUS:
        # No segment of the location is confirmed. Either the model says the
        # location can not be the one the message describes, or the path text
        # has two readings and nothing says which one msgspec wrote. The path is
        # still handed back for a human to read, and no value there is the
        # offending one.
        return ErrorInfoDetail(
            msg=error.msg, type=error.type, loc=_render_loc(loc), ctx=error.ctx,
            loc_resolved=False)

    keys, value, loc_resolved = resolved
    # `_NO_VALUE` is the walk's own "reached the entry, nothing to collect".
    # Every other value is the caller's, `UNSET` and `NODEFAULT` included: they
    # are values the data can hold, so the flag says whether one was collected
    # and never whether it happens to equal a sentinel.
    if value is _NO_VALUE:
        error_value = UNSET
        error_value_resolved = False
    else:
        # `NODEFAULT` can not be stored in a struct field, it breaks json encoding
        error_value = UNSET if value is NODEFAULT else value
        error_value_resolved = True
    return ErrorInfoDetail(
        msg=error.msg, type=error.type, loc=tuple(keys), ctx=error.ctx,
        error_value=error_value,
        # The walk knows where it stopped: every segment it consumed names a
        # concrete entry, and it says so only when it reached the end of the
        # path. A dict key that happens to be the string `...` is a real key,
        # not a placeholder left behind.
        loc_resolved=loc_resolved,
        error_value_resolved=error_value_resolved,
    )


@overload
def convert_with_error(
        data: Any,
        model_or_decoder: "Type[T]",
) -> T_error_result: ...


@overload
def convert_with_error(
        data: Any,
        model_or_decoder: "Union[JsonDecoder[T], MsgpackDecoder[T]]",
) -> T_error_result: ...


def convert_with_error(data, model_or_decoder, **kwargs):
    """
    Convert an in-memory object, returning the first error instead of raising.

    A validation failure comes back as an ErrorInfo, a wrong argument (an
    illegal type hint) still raises TypeError, since that is a caller bug
    rather than bad data.

    Args:
        data (Any): The raw value that failed validation
        model_or_decoder: The target type to convert into, or a msgspec decoder
            to take `.type` / `.strict` / `.dec_hook` from
        **kwargs: Options of the equivalent `msgspec.convert` call (`strict`,
            `from_attributes`, `dec_hook`, `builtin_types`, `str_keys`), they
            override the decoder ones

    Returns:
        tuple[Any, ErrorInfo | NODEFAULT]: (obj, NODEFAULT) on success,
            (NODEFAULT, error) on failure
    """
    decoder, model, options = get_decoder_model(model_or_decoder, options=kwargs)
    try:
        return convert(data, type=model, **options), NODEFAULT
    except ValidationError as e:
        return NODEFAULT, parse_msgspec_error(e)
    except Exception as e:
        # A bare exception means either the value or the model can not be read
        # at all; the model probe tells the caller's bug from bad data. A
        # decoder was built from a model msgspec accepted, so only a typehint
        # is asked
        if decoder is None and not is_model_supported(model, options):
            raise
        return NODEFAULT, parse_msgspec_error(e)


@overload
def load_json_with_error(
        data: T_json_data,
        model_or_decoder: "Type[T]",
) -> T_error_result: ...


@overload
def load_json_with_error(
        data: T_json_data,
        model_or_decoder: "JsonDecoder[T]",
) -> T_error_result: ...


def load_json_with_error(data, model_or_decoder):
    """
    Decode a json payload, returning the first error instead of raising.

    This function never raises for bad data: a validation failure, a malformed
    or truncated payload, an invalid utf-8 and a payload type the decoder can
    not read all come back as an ErrorInfo. The location is left as msgspec
    reports it, so dict entries keep the `...` / `...key` placeholder. Use
    load_json_with_error_detail() to get the concrete key. A TypeError is still
    raised for a wrong argument, such as an illegal type hint or a msgpack
    decoder, since that is a caller bug rather than bad data.

    Args:
        data (bytes | bytearray | memoryview | str): Json payload. Any other
            value is reported as an unreadable input
        model_or_decoder: The target type to decode into, or a
            msgspec.json.Decoder, which decodes the payload as it is. A msgpack
            decoder raises TypeError.

    Returns:
        tuple[Any, ErrorInfo | NODEFAULT]: (obj, NODEFAULT) on success,
            (NODEFAULT, error) on failure
    """
    # `model` is bound for both kinds of argument, so the `type=` call site
    # below never reads an unbound name. A decoder decodes the payload itself,
    # only a typehint reaches that call. The `convert` options are not resolved
    # here, nothing on this path reads them. The class check is the same exact
    # type comparison get_decoder_model() does, and the message comes from the
    # same builder.
    cls = type(model_or_decoder)
    if cls is JsonDecoder:
        decoder = model_or_decoder
        model = decoder.type
    elif cls is MsgpackDecoder:
        raise TypeError(_type_error('load_json_with_error', 'json', 'msgpack'))
    else:
        decoder = None
        model = model_or_decoder

    try:
        if decoder is None:
            return decode_json(data, type=model), NODEFAULT
        return decoder.decode(data), NODEFAULT
    except DECODE_ERRORS as e:
        return NODEFAULT, parse_msgspec_error(e)
    except Exception as e:
        # A payload type the decoder can not read is bad data, not a caller bug;
        # only a model / option msgspec refuses is still raised. A decoder was
        # built from a model msgspec accepted, so only a typehint is asked
        if decoder is None and not is_model_supported(model):
            raise
        return NODEFAULT, parse_msgspec_error(e)


@overload
def load_msgpack_with_error(
        data: T_msgpack_data,
        model_or_decoder: "Type[T]",
) -> T_error_result: ...


@overload
def load_msgpack_with_error(
        data: T_msgpack_data,
        model_or_decoder: "MsgpackDecoder[T]",
) -> T_error_result: ...


def load_msgpack_with_error(data, model_or_decoder):
    """
    Decode a msgpack payload, returning the first error instead of raising.

    This function never raises for bad data: a validation failure, a malformed
    or truncated payload, an invalid utf-8 and a payload type the decoder can
    not read all come back as an ErrorInfo. The location is left as msgspec
    reports it, so dict entries keep the `...` / `...key` placeholder. Use
    load_msgpack_with_error_detail() to get the concrete key. A TypeError is
    still raised for a wrong argument, such as an illegal type hint or a json
    decoder, since that is a caller bug rather than bad data.

    Args:
        data (bytes | bytearray | memoryview): Msgpack payload. Any other value
            is reported as an unreadable input
        model_or_decoder: The target type to decode into, or a
            msgspec.msgpack.Decoder, which decodes the payload as it is. A json
            decoder raises TypeError.

    Returns:
        tuple[Any, ErrorInfo | NODEFAULT]: (obj, NODEFAULT) on success,
            (NODEFAULT, error) on failure
    """
    # `model` is bound for both kinds of argument, so the `type=` call site
    # below never reads an unbound name. A decoder decodes the payload itself,
    # only a typehint reaches that call. The `convert` options are not resolved
    # here, nothing on this path reads them. The class check is the same exact
    # type comparison get_decoder_model() does, and the message comes from the
    # same builder.
    cls = type(model_or_decoder)
    if cls is MsgpackDecoder:
        decoder = model_or_decoder
        model = decoder.type
    elif cls is JsonDecoder:
        raise TypeError(_type_error('load_msgpack_with_error', 'msgpack', 'json'))
    else:
        decoder = None
        model = model_or_decoder

    try:
        if decoder is None:
            return decode_msgpack(data, type=model), NODEFAULT
        return decoder.decode(data), NODEFAULT
    except DECODE_ERRORS as e:
        return NODEFAULT, parse_msgspec_error(e)
    except Exception as e:
        # A payload type the decoder can not read is bad data, not a caller bug;
        # only a model / option msgspec refuses is still raised. A decoder was
        # built from a model msgspec accepted, so only a typehint is asked
        if decoder is None and not is_model_supported(model):
            raise
        return NODEFAULT, parse_msgspec_error(e)


@overload
def convert_with_error_detail(
        data: Any,
        model_or_decoder: "Type[T]",
) -> T_detail_result: ...


@overload
def convert_with_error_detail(
        data: Any,
        model_or_decoder: "Union[JsonDecoder[T], MsgpackDecoder[T]]",
) -> T_detail_result: ...


def convert_with_error_detail(data, model_or_decoder, **kwargs):
    """
    Convert an in-memory object, returning the first error with the offending value.

    Nothing is repaired: the data and the error are left untouched. The key
    search uses the same options as the convert call, so a `strict=False` call
    points at the entry that really failed, not at one the parser rejected for
    the wrong rules.

    Locating the failing entry validates the entries again, so user code that
    the conversion runs (a `dec_hook`, a `Struct.__post_init__`) runs again as
    well, and its side effects happen a second time. See resolve_error().

    A `msgspec.Raw` field can not be built from an in-memory object: `convert`
    stops there, so the location it reports names the raw field and not the
    error behind it, if any. A placeholder `Raw` is pinned at that location and
    the value is validated again, the same way a dict entry is judged by the key
    search, so a real error still comes back with its own location and value.
    When only the raw field complains there is no verdict to report, and the
    call is answered with `INPUT_REJECTED` instead of a location that looks
    precise while it only names the raw field.

    Args:
        data (Any): The raw value that failed validation
        model_or_decoder: The target type to convert into, or a msgspec decoder
            to take `.type` / `.strict` / `.dec_hook` from
        **kwargs: Options of the equivalent `msgspec.convert` call (`strict`,
            `from_attributes`, `dec_hook`, `builtin_types`, `str_keys`), they
            override the decoder ones

    Returns:
        tuple[Any, ErrorInfoDetail | NODEFAULT]: (obj, NODEFAULT) on success,
            (NODEFAULT, detail) on failure
    """
    decoder, model, options = get_decoder_model(model_or_decoder, options=kwargs)
    try:
        return convert(data, type=model, **options), NODEFAULT
    except ValidationError as e:
        error, text = _parse_msgspec_error_with_path(e)
    except Exception as e:
        # A bare exception means either the value or the model can not be read
        # at all; the model probe tells the caller's bug from bad data. There is
        # no verdict to walk: the error located nothing. A decoder was built
        # from a model msgspec accepted, so only a typehint is asked
        if decoder is None and not is_model_supported(model, options):
            raise
        return NODEFAULT, _unresolved_detail(parse_msgspec_error(e), ())

    # Only `convert` reports here, and it rejects an already decoded object at a
    # `msgspec.Raw` field, so a raw-shaped error is that artifact and not a data
    # error. The field itself can not be judged: what matters is the error it
    # hides, so the value is validated again with a placeholder raw pinned at
    # the reported location.
    if error.ctx.may_raw_rejection:
        # The location is the one of the error that call reports, not the first,
        # and so is the text it was split from: that call parsed its own message
        error = _validate_entry(data, model, options)
        text = ''
    if error is None or error is NODEFAULT:
        # Only a raw field complains: every value is the one the caller passed,
        # but an in-memory object can never build a raw field, so there is no
        # verdict to hand back
        return NODEFAULT, ErrorInfoDetail(
            msg=MSG_RAW_FROM_MEMORY, type=ErrorType.INPUT_REJECTED, loc=(),
            # The verdict is about the call, not about an entry of the data:
            # there is no location to confirm
            loc_resolved=False)
    # The model and the options are already resolved, `resolve_error` would
    # resolve them a second time from the same arguments
    return NODEFAULT, _resolve_error_with(error, data, model, options, text)


@overload
def load_json_with_error_detail(
        data: T_json_data,
        model_or_decoder: "Type[T]",
) -> T_detail_result: ...


@overload
def load_json_with_error_detail(
        data: T_json_data,
        model_or_decoder: "JsonDecoder[T]",
) -> T_detail_result: ...


def load_json_with_error_detail(data, model_or_decoder):
    """
    Decode a json payload, returning the first error with the offending value.

    On failure the raw payload is decoded a second time without a target type so
    the error location can be walked. The typed decode stops at the first value
    error, so a later malformed byte never raises, and the second decode is
    allowed to fail: the location then keeps msgspec's placeholders and
    `error_value` stays UNSET, instead of a guess.

    Nothing is repaired: the payload, the data and the error are left untouched.

    Locating the failing entry validates the entries again, so user code that
    the conversion runs (a `dec_hook`, a `Struct.__post_init__`) runs again as
    well, and its side effects happen a second time. See resolve_error().

    Args:
        data (bytes | bytearray | memoryview | str): Json payload. Any other
            value is reported as an unreadable input
        model_or_decoder: The target type to decode into, or a
            msgspec.json.Decoder, which decodes the payload as it is. A msgpack
            decoder raises TypeError.

    Returns:
        tuple[Any, ErrorInfoDetail | NODEFAULT]: (obj, NODEFAULT) on success,
            (NODEFAULT, detail) on failure
    """
    # The class check is the same exact type comparison get_decoder_model()
    # does, and the message comes from the same builder. `model` is bound for
    # both kinds of argument, a decoder decodes the payload itself and only a
    # typehint reaches the `type=` call.
    cls = type(model_or_decoder)
    if cls is JsonDecoder:
        decoder = model_or_decoder
        model = decoder.type
    elif cls is MsgpackDecoder:
        raise TypeError(_type_error('load_json_with_error_detail', 'json', 'msgpack'))
    else:
        decoder = None
        model = model_or_decoder

    try:
        if decoder is None:
            return decode_json(data, type=model), NODEFAULT
        return decoder.decode(data), NODEFAULT
    except DECODE_ERRORS as e:
        error, text = _parse_msgspec_error_with_path(e)
    except Exception as e:
        # A payload type the decoder can not read is bad data, not a caller bug;
        # only a model / option msgspec refuses is still raised. Nothing was
        # decoded, so there is no value to walk and nothing to locate. A decoder
        # was built from a model msgspec accepted, so only a typehint is asked
        if decoder is None and not is_model_supported(model):
            raise
        return NODEFAULT, _unresolved_detail(parse_msgspec_error(e), ())

    # The key search must validate with the rules the payload was decoded with,
    # and nothing but that search reads them: the happy path above is a plain
    # decode, so the `convert` options are only resolved here
    _, model, options = get_decoder_model(
        model_or_decoder, JsonDecoder, {'str_keys': True}, 'load_json_with_error_detail')

    # The typed decode stops at the first value error, so a later malformed
    # byte is never reached: the second decode is allowed to fail
    repaired = False
    try:
        raw = decode_json(data)
    except UnicodeDecodeError:
        # A `msgspec.Raw` field keeps the payload bytes, so the typed decode
        # reads a string that an untyped decode rejects. Rewriting the invalid
        # bytes is enough to find the failing key, the same way the msgpack
        # family does it.
        try:
            raw = decode_json(_replace_invalid_utf8(data))
        except DECODE_ERRORS:
            raw = NODEFAULT
        else:
            repaired = True
    except DecodeError as failure:
        # 0.23.0 reports an invalid utf-8 byte as a plain `DecodeError`; anything
        # else means there is no value to walk
        if is_invalid_utf8_decode_error(failure):
            try:
                raw = decode_json(_replace_invalid_utf8(data))
            except DECODE_ERRORS:
                raw = NODEFAULT
            else:
                repaired = True
        else:
            raw = NODEFAULT
    except DECODE_ERRORS:
        raw = NODEFAULT
    if raw is NODEFAULT:
        # No raw data to walk, the location keeps msgspec's placeholders
        return NODEFAULT, _unresolved_detail(error, error.loc)
    detail = _resolve_error_with(error, raw, model, options, text)
    if repaired and _contains_replacement(detail.error_value):
        # The located value holds a character the repair wrote, it is not the
        # real one. The location is still useful, the value is not handed back.
        detail = ErrorInfoDetail(
            msg=detail.msg, type=detail.type, loc=detail.loc, ctx=detail.ctx,
            loc_resolved=detail.loc_resolved,
        )
    return NODEFAULT, detail


# The container kinds the replacement walk descends into. A frozenset lookup is
# one hash probe, a tuple would compare every entry, and a scalar is the common
# case in a decoded payload.
_CONTAINER_TYPES = frozenset({list, tuple, set, frozenset})


def _contains_replacement(value):
    """
    Check whether a value holds the character the byte repair writes.

    The repair rewrites an invalid utf-8 sequence to U+FFFD, so a value that
    holds one may not be the value the payload had. Only the value itself is
    walked, the rest of the document is not touched.

    The walk collects the next level into a fresh list and iterates the current
    one with `for`: a `pop()` per item costs more than the two loop conditions,
    and the level order does not matter for a yes / no answer.

    Args:
        value (Any): Value to check, a container is walked

    Returns:
        bool: True if a U+FFFD character is reachable
    """
    level = [value]
    while level:
        current, level = level, []
        for item in current:
            item_type = type(item)
            if item_type is str:
                if '\ufffd' in item:
                    return True
            elif item_type is dict:
                level.extend(item.keys())
                level.extend(item.values())
            elif item_type in _CONTAINER_TYPES:
                level.extend(item)
    return False


def _replace_invalid_utf8(data):
    """
    Rewrite the invalid utf-8 bytes of a json payload to U+FFFD.

    Args:
        data (bytes | bytearray | memoryview | str): Payload to rewrite, a str
            payload is already text and is returned as it is

    Returns:
        str: The payload as text, every invalid sequence replaced
    """
    if isinstance(data, str):
        return data
    return bytes(data).decode('utf-8', errors='replace')


@overload
def load_msgpack_with_error_detail(
        data: T_msgpack_data,
        model_or_decoder: "Type[T]",
) -> T_detail_result: ...


@overload
def load_msgpack_with_error_detail(
        data: T_msgpack_data,
        model_or_decoder: "MsgpackDecoder[T]",
) -> T_detail_result: ...


def load_msgpack_with_error_detail(data, model_or_decoder):
    """
    Decode a msgpack payload, returning the first error with the offending value.

    On failure the raw payload is decoded a second time without a target type so
    the error location can be walked. The typed decode stops at the first value
    error, so a later malformed byte never raises, and the second decode is
    allowed to fail: the location then keeps msgspec's placeholders and
    `error_value` stays UNSET, instead of a guess.

    Nothing is repaired: the payload, the data and the error are left untouched.

    Locating the failing entry validates the entries again, so user code that
    the conversion runs (a `dec_hook`, a `Struct.__post_init__`) runs again as
    well, and its side effects happen a second time. See resolve_error().

    Args:
        data (bytes | bytearray | memoryview): Msgpack payload. Any other value
            is reported as an unreadable input
        model_or_decoder: The target type to decode into, or a
            msgspec.msgpack.Decoder, which decodes the payload as it is. A json
            decoder raises TypeError.

    Returns:
        tuple[Any, ErrorInfoDetail | NODEFAULT]: (obj, NODEFAULT) on success,
            (NODEFAULT, detail) on failure
    """
    # The class check is the same exact type comparison get_decoder_model()
    # does, and the message comes from the same builder. `model` is bound for
    # both kinds of argument, a decoder decodes the payload itself and only a
    # typehint reaches the `type=` call.
    cls = type(model_or_decoder)
    if cls is MsgpackDecoder:
        decoder = model_or_decoder
        model = decoder.type
    elif cls is JsonDecoder:
        raise TypeError(_type_error('load_msgpack_with_error_detail', 'msgpack', 'json'))
    else:
        decoder = None
        model = model_or_decoder

    try:
        if decoder is None:
            return decode_msgpack(data, type=model), NODEFAULT
        return decoder.decode(data), NODEFAULT
    except DECODE_ERRORS as e:
        error, text = _parse_msgspec_error_with_path(e)
    except Exception as e:
        # A payload type the decoder can not read is bad data, not a caller bug;
        # only a model / option msgspec refuses is still raised. Nothing was
        # decoded, so there is no value to walk and nothing to locate. A decoder
        # was built from a model msgspec accepted, so only a typehint is asked
        if decoder is None and not is_model_supported(model):
            raise
        return NODEFAULT, _unresolved_detail(parse_msgspec_error(e), ())

    # The key search must validate with the rules the payload was decoded with,
    # and nothing but that search reads them: the happy path above is a plain
    # decode. Msgpack keys are not restricted to strings, so `str_keys` stays off
    _, model, options = get_decoder_model(
        model_or_decoder, MsgpackDecoder, None, 'load_msgpack_with_error_detail')

    # The typed decode stops at the first value error, so a later malformed
    # byte is never reached: the second decode is allowed to fail
    repaired = False
    try:
        raw = decode_msgpack(data)
    except UnicodeDecodeError:
        # A `msgspec.Raw` field keeps the payload bytes, so the typed decode
        # reads a string with invalid utf-8 that an untyped decode rejects.
        # Repairing the bytes is enough to find the failing key, but the
        # repaired value is not the real one, it is never handed back.
        try:
            raw = decode_msgpack(fixup_msgpack_unicode_slow(data, utf8_error='replace'))
        except DECODE_ERRORS:
            raw = NODEFAULT
        else:
            repaired = True
    except DecodeError as failure:
        # 0.23.0 reports an invalid utf-8 byte as a plain `DecodeError`; anything
        # else means there is no value to walk
        if is_invalid_utf8_decode_error(failure):
            try:
                raw = decode_msgpack(fixup_msgpack_unicode_slow(data, utf8_error='replace'))
            except DECODE_ERRORS:
                raw = NODEFAULT
            else:
                repaired = True
        else:
            raw = NODEFAULT
    except DECODE_ERRORS:
        raw = NODEFAULT
    if raw is NODEFAULT:
        # No raw data to walk, the location keeps msgspec's placeholders
        return NODEFAULT, _unresolved_detail(error, error.loc)
    detail = _resolve_error_with(error, raw, model, options, text)
    if repaired and _contains_replacement(detail.error_value):
        # The located value holds a character the repair wrote, it is not the
        # real one. The location is still useful, the value is not handed back.
        detail = ErrorInfoDetail(
            msg=detail.msg, type=detail.type, loc=detail.loc, ctx=detail.ctx,
            loc_resolved=detail.loc_resolved,
        )
    return NODEFAULT, detail
