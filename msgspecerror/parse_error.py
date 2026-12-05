from typing import Any, Tuple, Union

from msgspec import DecodeError, NODEFAULT, UNSET, Struct, field, to_builtins

from .const import MSG_INVALID_UTF8, MSGSPEC_0_22_PLUS, ErrorType
from .parse_ctx import ErrorCtx, KEY_got, get_length_ctx, get_number_ctx, get_pattern_ctx
from .parse_path import _DICT_KEY, KEY_at, KEY_at_check, KEY_at_key_in, _parse_error_path, _render_loc

# Placeholders msgspec leaves in an error path for a dict entry
PLACEHOLDER_VALUE = '...'
PLACEHOLDER_KEY = '...key'

# The error types whose message names the field it is about. A member of a Python
# `Enum` is read through `EnumMeta.__getattr__`, which is a Python call: these two
# are compared on every location a walk reads, so they are bound once here instead
_MISSING_FIELD = ErrorType.MISSING_FIELD
_UNKNOWN_FIELD = ErrorType.UNKNOWN_FIELD


def _loggable_value(value):
    """
    Turn a raw value into something `msgspec.json.encode` accepts.

    The offending value is delivered as the caller's own object, which may be a
    type msgspec does not know (an instance of a plain class, a `complex`) or a
    structure that refers to itself. Neither can be encoded, so a log line
    built from it would raise. This is the stand-in used by
    `ErrorInfo.to_log_dict()`.

    The value is converted the way msgspec would convert it, so a `bytes` or a
    `datetime` keeps its normal json form instead of becoming a repr. Only a
    value msgspec can not encode at all falls back to its `repr()`, which also
    handles a reference cycle (`{'a': {...}}`).

    Args:
        value (Any): The value to make loggable

    Returns:
        Any: Plain data `msgspec.json.encode` accepts
    """
    try:
        return to_builtins(value)
    except (TypeError, RecursionError):
        pass
    try:
        return repr(value)
    except Exception:
        # `__repr__` belongs to the caller's object and can raise anything. A
        # log line is the one place that must not fail because of it, so the
        # type name is the answer.
        return f'<{type(value).__name__} object>'


def _has_placeholder(loc):
    """
    Check whether an error location still holds a dict placeholder.

    Both placeholders have to be checked separately: `'...' in loc` is a tuple
    membership test, it does not match `'...key'`.

    Args:
        loc (tuple): Error location

    Returns:
        bool: True if the location still holds a placeholder
    """
    return PLACEHOLDER_VALUE in loc or PLACEHOLDER_KEY in loc


class ErrorInfo(Struct, omit_defaults=True):
    # Raw error message
    msg: str
    # Error type
    type: ErrorType
    # Error path
    # ('user', 'profile', 'age')
    # ('...', 'RepairThreshold')
    # ('items', '...key')
    # ('matrix', 0, 1, 'value')
    # note that:
    # - dict values are shown as [...] in msgspec, so they are parsed as "..."
    # - dict keys have specific error format, for compatibility we parsed as "...key"
    # - msgspec doesn't give the specific key/value in dict, path is just "..." and "...key" literally
    # - list index in loc will be int, not str
    loc: Tuple[Union[int, str]] = ()
    # Additional context info
    ctx: ErrorCtx = field(default_factory=ErrorCtx)

    def to_log_dict(self):
        """
        Return the error as plain data, ready for a structured log line.

        Every field is included, whatever its default, so a log consumer sees
        the same keys for every error. `type` is the name of the enum member and
        `ctx` is a plain dict. `loc` stays a tuple, the same value the error
        holds: `msgspec.json.encode()` writes it as an array either way, and a
        caller reading the dict back should not have to know it was serialised.

        `msgspec.json.encode(error)` works for this class as well; the method
        exists so that an `ErrorInfoDetail`, whose `error_value` can be any
        object, can be logged the same way.

        Returns:
            dict: Keys `msg`, `type`, `loc`, `ctx`, all json-encodable
        """
        return {
            'msg': self.msg,
            'type': self.type.name,
            'loc': self.loc,
            'ctx': to_builtins(self.ctx),
        }


class ErrorInfoDetail(ErrorInfo):
    """
    An ErrorInfo that carries the offending value.

    Attributes:
        error_value (Any): The offending value, msgspec.UNSET when there is no
            value to report. For a `...key` error this is the key itself. A
            value that happens to be `msgspec.UNSET` is delivered as it is: read
            `error_value_resolved` to tell it from "no value"
        loc_resolved (bool): True when `loc` is where the error is, as far as the
            walk that produced it can tell: it reached the end of the path and
            every segment named an entry the level holds. False says the location
            is only the one the message spelled and no walk confirmed it, which
            happens when the walk stops short, when the path text has two
            readings and nothing says which one msgspec wrote, when the location
            was never walked (a payload that can not be decoded again, a verdict
            about the call rather than an entry), or when the location was
            dropped before a walk. It is not a check for the placeholder text: a
            dict key that is literally the string `...` is a real key, and such a
            location is resolved, while a location with no placeholder in it can
            still be unconfirmed
        error_value_resolved (bool): True when a value was collected. This is the
            authoritative flag: it stays True when the collected value is
            `msgspec.UNSET` itself or `NODEFAULT` (the latter is delivered as
            `UNSET` because that sentinel can not be stored in a struct field)

    An `error_value` taken from an in-memory object is whatever the caller had:
    a plain class instance, a `complex`, or a structure that refers to itself.
    `msgspec.json.encode()` rejects those, so encode `to_log_dict()` instead of
    the error itself when the result goes into a log.
    """
    error_value: Any = UNSET
    loc_resolved: bool = False
    error_value_resolved: bool = False

    def to_log_dict(self):
        """
        Return the detail as plain data, ready for a structured log line.

        The same keys as `ErrorInfo.to_log_dict()`, plus `error_value`,
        `loc_resolved` and `error_value_resolved`. `error_value` is always
        present and is `None` when nothing was collected; the flag is what
        tells a value of `None` apart from no value at all.

        The value is converted the way msgspec converts it (`bytes` becomes
        base64 text, a `set` becomes a list). A value msgspec can not encode
        at all, and a value that refers to itself, is replaced by its `repr()`, so
        the result always encodes. Read `error_value` on the error itself when
        the raw object is needed.

        Returns:
            dict: Keys `msg`, `type`, `loc`, `ctx`, `error_value`, `loc_resolved`,
                `error_value_resolved`, all json-encodable
        """
        data = super().to_log_dict()
        # `UNSET` and `NODEFAULT` can not sit in a plain dict, and neither can
        # the objects msgspec does not encode; `_loggable_value()` covers all of
        # them. `None` is the stand-in for "nothing was collected".
        data['error_value'] = (
            _loggable_value(self.error_value) if self.error_value_resolved else None
        )
        data['loc_resolved'] = self.loc_resolved
        data['error_value_resolved'] = self.error_value_resolved
        return data


def _extract_got(remain):
    """Extract the ``got`` type string from the remainder after ``KEY_got``.

    ``remain`` starts with ``KEY_got`` (``', got '``).
    Returns the type name (text between the first pair of backticks) or ``None``.
    """
    if not remain.startswith(KEY_got):
        return None
    after = remain[len(KEY_got):]
    if after.startswith('`'):
        head, sep, _ = after[1:].partition('`')
        if sep:
            return head
    return None


def _make_error(error, error_type, ctx=NODEFAULT, expected=None, loc=None):
    """
    Create an ErrorInfo with the given message, type, optional ctx, and expected.

    A type mismatch whose expected type name can name a `msgspec.Raw` is marked
    with `ctx.may_raw_rejection`, and the flag is the whole message-level answer:

    - `Raw` has no type bit of its own, so only a raw target puts `raw`, `any` or
      an empty name in a message. A `Raw` in a union reports the name of the
      member that rejected the value, which is never one of those, so a union
      does not need to be looked at.
    - A dict key is the `str` taken from the payload and can never hold raw
      bytes, so a location that ends at a key is excluded.

    What the message cannot say is where it came from: `convert` rejects an
    already decoded object at a raw field, while the typed decoder takes the
    payload bytes there. The caller supplies that direction.

    Args:
        error (str): The raw error message.
        error_type (ErrorType): The classified error type.
        ctx (ErrorCtx | Type[NODEFAULT]): Pre-built context object to attach.
            When NODEFAULT, the default ErrorCtx() from ErrorInfo is used.
        expected (str | None): The expected type name, None when the message has
            no name to extract. An empty name is kept as an empty string, because
            that is what the message actually holds between the backticks.
        loc (tuple | None): Parsed error location, from
            `_get_error_path_marked()`. Only a type mismatch looks at it. Defaults
            to None, no location is known and the key form is then not excluded.

    Returns:
        ErrorInfo
    """
    if ctx is not NODEFAULT:
        err = ErrorInfo(msg=error, type=error_type, ctx=ctx)
    else:
        err = ErrorInfo(msg=error, type=error_type)
    if expected is not None:
        err.ctx.expected = expected
    # A raw field always reports through `Expected ..., got ...`, so only a type
    # mismatch can be a raw rejection. `Raw` has no type bit of its own: 0.22 and
    # later names it `raw`, before 0.22 it shares the typecode of `typing.Any`
    # and is named `any`, and a field carrying metadata has no name at all. The
    # sets do not overlap, an empty name is only accepted from the versions that
    # can produce it.
    # `dict[Raw, int]` reports its key, and a key is the `str` the decoder took
    # from the payload, never a raw field: the decoder rejects that key by
    # itself, so the message is a real error.
    # A miss leaves the flag alone: a Struct default is materialized on access,
    # so writing False here would create an `ErrorCtx` that was never there.
    if error_type is not ErrorType.TYPE_MISMATCH or expected is None:
        return err
    # A dict key placeholder sits at the end of a path and is a marker in a
    # location the parse layer wrote: a type mismatch there is the key's own
    # type, never a raw field, because the decoder rejects that key by itself.
    # A field that is named `...key` is a plain segment, so it does not answer
    # this question.
    if loc is not None and _DICT_KEY in loc:
        return err
    if MSGSPEC_0_22_PLUS:
        hit = expected == 'raw'
    else:
        hit = expected == 'any' or expected == ''
    if hit:
        err.ctx.may_raw_rejection = True
    return err


def is_invalid_utf8_decode_error(error):
    """
    Check whether a `DecodeError` carries the invalid utf-8 verdict msgspec
    0.23.0 reports.

    The JSON and MessagePack decoders used to raise the `UnicodeDecodeError` of
    the codec itself, which carries the offending bytes and their position. From
    0.23.0 they raise a plain `DecodeError` holding the fixed text
    `MSG_INVALID_UTF8` instead, so the message is the only thing left to read.

    A caller keeps its `except UnicodeDecodeError` clause untouched and asks this
    from its `except DecodeError` clause, so a payload is repaired the same way
    on both sides of the release.

    Only the message is compared: the clause that calls this has already caught
    a `DecodeError`, so testing the type again would decide the same question
    twice. A `DecodeError` built by `PyErr_SetString` holds one string argument,
    so `str()` is the message the decoder wrote.

    Args:
        error (DecodeError): The decode failure the caller caught

    Returns:
        bool: True when the payload held a byte sequence that is not utf-8
    """
    return str(error) == MSG_INVALID_UTF8


def get_error_type(error, loc=None):
    """
    Parse error message and return ErrorInfo with type and context set.

    Args:
        error (str): The error message
        loc (tuple | None): Parsed error location, from
            `_get_error_path_marked()`. Used to tell a dict key from a field when a
            type mismatch is classified, which is what `ErrorCtx.may_raw_rejection`
            needs. When None it is parsed here, and only for a type mismatch.
            The returned `ErrorInfo` keeps `loc` empty, the caller sets it.

    Returns:
        ErrorInfo: Result with type and ctx set, loc is an empty tuple.
    """
    # Group 2: Structural Errors
    if error.startswith('Object missing required field '):
        return ErrorInfo(msg=error, type=ErrorType.MISSING_FIELD)
    if error.startswith('Object contains unknown field '):
        return ErrorInfo(msg=error, type=ErrorType.UNKNOWN_FIELD)

    # Group 1: Expected ... errors
    if error.startswith('Expected'):
        # "Expected a hashable value, got `list` - at `$[0]`"
        # The part before `got` is a sentence, not a type name, so the generic
        # split below would read it as `expected` and the item type as the
        # remainder. The item type is the `got` side here.
        if error.startswith('Expected a hashable value, got `'):
            _, sep, after = error.partition('got `')
            got, sep, _ = after.partition('`')
            if sep:
                return _make_error(error, ErrorType.UNHASHABLE_VALUE, ErrorCtx(got=got))
            return _make_error(error, ErrorType.UNHASHABLE_VALUE)

        # parse expected
        _, sep, right = error.partition('`')
        if sep:
            expected, sep, right_right = right.partition('`')
            if sep:
                remain = right_right
            else:
                remain = error
                expected = None
        else:
            remain = error
            expected = None

        # Expected `array` of length
        # Check expect array before KEY_got, because it has KEY_got too
        if error.startswith('Expected `array` '):
            remaining = error[17:]
            ctx = get_length_ctx(remaining)
            return _make_error(error, ErrorType.ARRAY_LENGTH_CONSTRAINT, ctx, expected)

        # Expected `int`, got `str`
        if remain.startswith(KEY_got):
            got_val = _extract_got(remain)
            if loc is None:
                # The raw flag needs the path: a dict key can name a raw type
                # and still be a real error. The marked form is used even here,
                # so the flag is decided on the same spelling as everywhere else
                loc = _parse_error_path(error)[0]
            # `expected` goes into `_make_error`, it decides the raw flag
            err = _make_error(error, ErrorType.TYPE_MISMATCH, expected=expected, loc=loc)
            if got_val:
                err.ctx.got = got_val
            return err

        # Expected `datetime`/`time` with (a|no) timezone component
        if error.startswith('Expected `datetime` with a timezone'):
            return _make_error(error, ErrorType.TIMEZONE_CONSTRAINT, ErrorCtx(tz=True))
        if error.startswith('Expected `datetime` with no timezone'):
            return _make_error(error, ErrorType.TIMEZONE_CONSTRAINT, ErrorCtx(tz=False))
        if error.startswith('Expected `time` with a timezone'):
            return _make_error(error, ErrorType.TIMEZONE_CONSTRAINT, ErrorCtx(tz=True))
        if error.startswith('Expected `time` with no timezone'):
            return _make_error(error, ErrorType.TIMEZONE_CONSTRAINT, ErrorCtx(tz=False))

        # Expected `str` matching regex `<pattern>` - at `<Path>`
        if error.startswith('Expected `str` matching regex '):
            _, _, remaining = error.partition('matching regex ')
            ctx = get_pattern_ctx(remaining)
            return _make_error(error, ErrorType.PATTERN_CONSTRAINT, ctx, expected)

        # Expected `object` of length
        if error.startswith('Expected `object` '):
            remaining = error[18:]
            ctx = get_length_ctx(remaining)
            return _make_error(error, ErrorType.OBJECT_LENGTH_CONSTRAINT, ctx, expected)

        # Expected `str` of length <= 32
        if error.startswith('Expected `str` of length '):
            remaining = error[15:]
            ctx = get_length_ctx(remaining)
            return _make_error(error, ErrorType.LENGTH_CONSTRAINT, ctx, expected)

        # Expected `bytes` of length
        if error.startswith('Expected `bytes` of length '):
            remaining = error[17:]
            ctx = get_length_ctx(remaining)
            return _make_error(error, ErrorType.LENGTH_CONSTRAINT, ctx, expected)

        # Expected `int` >= 0
        if error.startswith('Expected `int` '):
            remaining = error[15:]
            if not remaining.startswith(KEY_at_check):
                ctx = get_number_ctx(remaining, expected=int)
                return _make_error(error, ErrorType.NUMERIC_CONSTRAINT, ctx, expected)

        # Expected `float`
        if error.startswith('Expected `float` '):
            remaining = error[17:]
            if not remaining.startswith(KEY_at_check):
                ctx = get_number_ctx(remaining, expected=float)
                return _make_error(error, ErrorType.NUMERIC_CONSTRAINT, ctx, expected)

        # Expected `decimal`
        if error.startswith('Expected `decimal` '):
            remaining = error[19:]
            if not remaining.startswith(KEY_at_check):
                ctx = get_number_ctx(remaining, expected=float)
                return _make_error(error, ErrorType.NUMERIC_CONSTRAINT, ctx, expected)

        # TOKEN_TYPE_MISMATCH: "Expected `<type>` - at <Path>" without ", got"
        # Must be after all specific Expected patterns to avoid false matches.
        if remain.startswith(KEY_at) or remain.startswith(KEY_at_key_in):
            return _make_error(error, ErrorType.TOKEN_TYPE_MISMATCH, expected=expected)

    # Group 4: Invalid Value Errors
    if error.startswith('Invalid enum value '):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_ENUM_VALUE)
    if error.startswith('Invalid value '):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_TAG_VALUE)

    if error.startswith('Invalid RFC3339 encoded datetime'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_DATETIME)
    if error.startswith('Invalid RFC3339 encoded date'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_DATE)
    if error.startswith('Invalid RFC3339 encoded time'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_TIME)
    if error.startswith('Invalid ISO8601 duration'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_DURATION)
    if error.startswith("Only units"):
        return ErrorInfo(msg=error, type=ErrorType.UNSUPPORTED_DURATION_UNITS)

    if error.startswith('Invalid MessagePack timestamp'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_MSGPACK_TIMESTAMP)
    if error.startswith('Invalid epoch timestamp'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_EPOCH_TIMESTAMP)

    if error.startswith('Invalid UUID'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_UUID)
    if error.startswith('Invalid base64 encoded string'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_BASE64_STRING)
    if error.startswith('Invalid decimal string'):
        return ErrorInfo(msg=error, type=ErrorType.INVALID_DECIMAL_STRING)

    # Group 5: Out of Range Errors
    if error.startswith('Timestamp is out of range'):
        return ErrorInfo(msg=error, type=ErrorType.TIMESTAMP_OUT_OF_RANGE)
    if error.startswith('Duration is out of range'):
        return ErrorInfo(msg=error, type=ErrorType.DURATION_OUT_OF_RANGE)
    if error.startswith('Integer value out of range'):
        return ErrorInfo(msg=error, type=ErrorType.INTEGER_OUT_OF_RANGE)
    if error.startswith('Number out of range'):
        return ErrorInfo(msg=error, type=ErrorType.NUMBER_OUT_OF_RANGE)

    # Group 6: Wrapped Errors
    # JSON_MALFORMED: "JSON is malformed: <reason> (byte <pos>)"
    if error.startswith('JSON is malformed:'):
        return ErrorInfo(msg=error, type=ErrorType.JSON_MALFORMED)

    # MSGPACK_MALFORMED: "MessagePack data is malformed: <reason> (byte <pos>)"
    if error.startswith('MessagePack data is malformed:'):
        return ErrorInfo(msg=error, type=ErrorType.MSGPACK_MALFORMED)

    # Truncated data: same message for both JSON and msgpack DecodeError
    if error == 'Input data was truncated':
        return ErrorInfo(msg=error, type=ErrorType.DATA_TRUNCATED)

    # ENCODE_ERROR: "Can't encode <obj> longer than 2**32 - 1"
    if error.startswith("Can't encode "):
        return ErrorInfo(msg=error, type=ErrorType.ENCODE_ERROR)

    # 0.23.0: an invalid utf-8 byte in a JSON / MessagePack payload is a
    # `DecodeError` with this fixed text, it was a `UnicodeDecodeError` before
    if error == 'Invalid UTF-8 encoded string':
        return ErrorInfo(msg=error, type=ErrorType.UNICODE_DECODE_ERROR)

    # UNICODE_DECODE_ERROR: a codec rejected the unicode of the input.
    # - "'<codec>' codec can't decode byte <byte>..."      invalid start / continuation byte
    # - "'<codec>' codec can't decode bytes in position ..." truncated sequence
    # - "'<codec>' codec can't encode character <char>..." a str payload holding a
    #   lone surrogate, msgspec encodes the payload to utf-8 before parsing it
    if error.startswith("'"):
        _, sep, msg = error[1:].partition("'")
        if sep:
            if msg.startswith(" codec can't decode byte") or msg.startswith(" codec can't encode char"):
                return ErrorInfo(msg=error, type=ErrorType.UNICODE_DECODE_ERROR)

    # WRAPPED_ERROR: catch-all for any remaining unmatched messages,
    # typically user-code errors from dec_hook, __post_init__, etc.
    return ErrorInfo(msg=error, type=ErrorType.WRAPPED_ERROR)


def _parse_msgspec_error_marked(error):
    """
    Parse an error, keeping the placeholders of its location marked.

    The result is internal: `loc` holds `_DICT_VALUE` / `_DICT_KEY` where msgspec
    wrote a placeholder, so a walker decides `part is _DICT_VALUE` instead of
    comparing text, and no walker has to tokenize the message again to find out.
    Only the delivery points render it, see `_render_error()`.

    Args:
        error (str | Exception): The raw error message, see parse_msgspec_error()

    Returns:
        ErrorInfo: The parsed error, its location holds markers
    """
    return _parse_msgspec_error_with_path(error)[0]


def _parse_msgspec_error_with_path(error):
    """
    Parse an error, keeping its location marked and the path text with it.

    The text is the one the location was split from, so a walker that holds the
    names of a level can read a name holding `.` or `[` from it without
    tokenizing the message a second time. Only the parse that produced the
    location can hand it back: the location alone does not say where such a name
    begins.

    Args:
        error (str | Exception): The raw error message, see parse_msgspec_error()

    Returns:
        tuple[ErrorInfo, str]: (error, text) — the parsed error with markers, and
            the path text as msgspec wrote it, '' when the message carries no path
    """
    msg = str(error)
    # msgspec wraps a ValueError / TypeError raised by user code in a
    # `ValidationError` and sets the original exception as the cause, see
    # `ms_maybe_wrap_validation_error()`. Such a message is the user's own text,
    # not one of msgspec's, so classifying it by its shape would be wrong: a
    # `dec_hook` that raises `ValueError('Expected `raw`, got `int`')` must not
    # be read as a raw field rejection. msgspec still appends the path it
    # reached, so the location is parsed like any other.
    if getattr(error, '__cause__', None) is not None:
        marked, text = _parse_error_path(msg)
        result = ErrorInfo(msg=msg, type=ErrorType.WRAPPED_ERROR)
    elif _is_unreadable_input_error(error):
        # A bare TypeError / BufferError / ValueError is how a codec refuses a
        # value it can not read at all: a non-buffer payload, a non-contiguous
        # or released view, an object convert can not index. msgspec stopped
        # before it read a value, so this verdict carries no path: there is
        # nothing to split off and the error points at no location.
        return ErrorInfo(msg=msg, type=ErrorType.INPUT_REJECTED), ''
    else:
        # The type is decided on the marked location: it compares segments to
        # the text msgspec writes, and `_make_error()` knows both spellings
        marked, text = _parse_error_path(msg)
        result = get_error_type(msg, marked)
    result.loc = marked
    return result, text


def _is_unreadable_input_error(error):
    """
    Check whether an exception is the codec refusing the value it was given.

    A model or an argument msgspec does not support is raised as a bare
    `TypeError` as well, so the caller has to probe the model before it treats
    one of these as a data error. This function only answers the shape of the
    exception; `parse_msgspec_error()` reports the verdict as `INPUT_REJECTED`.

    `UnicodeDecodeError` / `UnicodeEncodeError` are `ValueError` subclasses but
    carry a verdict on the text of the payload, so they are classified by their
    message like before. A string is not an exception and keeps the text based
    classification it had.

    Args:
        error (str | Exception): The value the parse layer was handed

    Returns:
        bool: True for a bare exception that means "this value could not be read"
    """
    if isinstance(error, DecodeError):
        # msgspec's own verdict on the data, classified by its message. Both
        # `DecodeError` and `ValidationError` are `ValueError` subclasses, so
        # this branch has to come first
        return False
    if isinstance(error, (TypeError, BufferError)):
        return True
    if isinstance(error, ValueError) and not isinstance(error, UnicodeError):
        return True
    return False


def _render_error(error):
    """
    Copy an error whose location holds markers, rendering every marker as text.

    This is the boundary between the internal representation and a value handed
    to a caller: a public location holds `int` / `str` only, so it can be JSON
    encoded and compared to the text msgspec wrote. An error without a marker is
    returned as it is, so the common case allocates nothing, and rendering twice
    gives the same answer.

    Args:
        error (ErrorInfo): The error to render

    Returns:
        ErrorInfo: `error` itself when its location holds no marker, a rendered
            copy of the same kind otherwise
    """
    loc = error.loc
    if type(loc) is not tuple:
        # Not a path, so no marker: a caller rejects it as it is
        return error
    rendered = _render_loc(loc)
    if rendered is loc:
        return error
    if isinstance(error, ErrorInfoDetail):
        # A detail promises more than a location, and the copy has to keep it
        return ErrorInfoDetail(
            msg=error.msg, type=error.type, loc=rendered, ctx=error.ctx,
            error_value=error.error_value, loc_resolved=error.loc_resolved,
            error_value_resolved=error.error_value_resolved)
    return ErrorInfo(msg=error.msg, type=error.type, loc=rendered, ctx=error.ctx)


def parse_msgspec_error(error: Union[str, Exception]) -> ErrorInfo:
    """
    Parse plain text error message like "Expected `int`, got `str` - at `$.user.profile.age`"
    into structured ErrorInfo object.
    This makes msgspec more pydantic.

    Args:
        error (str | Exception): The raw error message or a
            msgspec.ValidationError instance. An exception carrying a `__cause__`
            is a message from user code wrapped by msgspec, so it is reported as
            `WRAPPED_ERROR` rather than classified by its text. A bare
            `TypeError` / `BufferError` / `ValueError` is the codec refusing a
            value it can not read at all, so it is reported as `INPUT_REJECTED`
            and carries no location.

    Returns:
        ErrorInfo: Structured error with type, location, and context.

    Examples:
        Basic usage with a raw error string::

            >>> err = parse_msgspec_error(
            ...     "Expected `int`, got `str` - at `$.user.age`")
            >>> print(err)
            ErrorInfo(msg='Expected `int`, got `str` - at `$.user.age`',
                      type=<ErrorType.TYPE_MISMATCH>,
                      loc=('user', 'age'))

        With a caught msgspec.ValidationError::

            >>> try:
            ...     msgspec.json.Decoder(int).decode(b'"not_an_int"')
            ... except msgspec.ValidationError as e:
            ...     err = parse_msgspec_error(e)
            ...     print(err.type)
            <ErrorType.TYPE_MISMATCH>
            ...     print(err.loc)
            ()

        Constraint errors carry context::

            >>> from typing_extensions import Annotated
            >>> T = Annotated[int, msgspec.Meta(ge=18)]
            >>> try:
            ...     msgspec.json.Decoder(T).decode(b'15')
            ... except msgspec.ValidationError as e:
            ...     err = parse_msgspec_error(e)
            ...     print(f"type={err.type}, ge={err.ctx.ge}")
            type=<ErrorType.NUMERIC_CONSTRAINT>, ge=18
    """
    info = _parse_msgspec_error_marked(error)
    # The error was just built here and nobody else holds it, so the location is
    # rendered in place: the same value without a second Struct. A location
    # without a marker is returned by `_render_loc()` as it is
    info.loc = _render_loc(info.loc)
    return info
