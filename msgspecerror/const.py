from enum import Enum
from typing import Literal, Union

import msgspec
from msgspec import NODEFAULT, DecodeError, EncodeError, ValidationError


def _parse_msgspec_version(version):
    """
    Parse the leading numeric components of a msgspec version string.

    Everything after the first `+` (the local version segment) is ignored,
    and a `dev` suffix is cut from the component it is attached to.

    Args:
        version (str): Version string, e.g. `0.19.0`, `0.21.2.dev27+gebdc7337a`

    Returns:
        tuple[int]: At most three leading numeric components, e.g. `(0, 21, 2)`.
            Missing components are not padded with zeros, because the tuple is
            compared against a version tuple directly and a shorter tuple sorts
            before its zero-padded form, so `(0, 19)` < `(0, 19, 0)`.
    """
    parts = []
    for chunk in version.partition('+')[0].split('.'):
        digits = chunk.partition('dev')[0]
        # isdecimal, not isdigit: characters like '²' pass isdigit but
        # make int() raise ValueError
        if not digits.isdecimal():
            break
        parts.append(int(digits))
        if len(parts) == 3:
            break
    return tuple(parts)


# The installed msgspec version, parsed once. Every feature flag below is a
# plain comparison against it, so a new release only needs another threshold
# here instead of another call to `_parse_msgspec_version()`.
MSGSPEC_MAJOR_VERSION = _parse_msgspec_version(msgspec.__version__)

# msgspec 0.19 is the first release whose `convert` accepts a `Raw` instance.
# Before it, a model with a `Raw` field can only be built by decoding a payload,
# so the repair families need the encode/decode fallback on older versions.
MSGSPEC_0_19_PLUS = MSGSPEC_MAJOR_VERSION >= (0, 19)

# msgspec 0.22 is the first release that names a `Raw` target `raw` in an error
# message. Before it, `Raw` shares the typecode of `typing.Any` and is named
# `any`, and a required TypedDict field or a dataclass field with a
# `default_factory` is named with an empty string. Both sides are fixed now:
# a released version never changes its message, so the type name a raw
# rejection can carry is decided by this flag alone.
MSGSPEC_0_22_PLUS = MSGSPEC_MAJOR_VERSION >= (0, 22)

# msgspec 0.23 is the first release that reports an invalid utf-8 byte in a JSON
# or MessagePack string as a `DecodeError` holding `MSG_INVALID_UTF8`, so the
# codec name, the offending byte and its position are gone from the message.
# Before it the codecs raised the `UnicodeDecodeError` themselves, and that
# exception is what the msgpack fast fixup locates the failing string by. The
# text is fixed by a released version, so the repair decides on the exception it
# actually caught and this flag only documents and tests the shape.
MSGSPEC_0_23_PLUS = MSGSPEC_MAJOR_VERSION >= (0, 23)
MSG_INVALID_UTF8 = 'Invalid UTF-8 encoded string'

# Errors a call into msgspec may raise on bad input. Both codec directions are
# listed: a bytes payload is decoded to str (UnicodeDecodeError on an invalid
# utf-8 byte before 0.23.0, a DecodeError holding the same verdict from 0.23.0
# on), while a str payload is encoded to utf-8 first, because the parsers scan
# bytes (UnicodeEncodeError on a lone surrogate). UnicodeEncodeError is also an
# ENCODE_ERRORS member, the two tuples overlap on purpose.
DECODE_ERRORS = (ValidationError, DecodeError, UnicodeDecodeError, UnicodeEncodeError)
ENCODE_ERRORS = (EncodeError, UnicodeEncodeError)
MAXIMUM_REPAIR = 100

# Verdict for an object that can not be validated at all: a `msgspec.Raw` field
# needs the payload bytes, which `convert` does not have. Both the repair family
# and `convert_with_error_detail()` report the same text, so a caller can match
# on the message and not only on the type.
MSG_RAW_FROM_MEMORY = 'Input rejected: a msgspec.Raw field can not be built from an in-memory object'
MSG_RAW_FROM_DECODED = 'Input rejected: a msgspec.Raw field can not be built from a decoded object'

# Verdict for an error whose location contradicts the model. An unknown field is
# reported by a key the model does not declare, so a location that names a
# declared field was built from the message text, not reported by msgspec: no
# repair based on it can be trusted.
MSG_LOCATION_CONFLICT = 'Input rejected: the error location conflicts with the model'

# Verdict for a repair that keeps writing the same place. A repair writes a value
# that passed validation, so the very same error at the very same location means
# the location was not where the error came from: the path text pointed at a
# healthy field. The write can never fix it, so the loop stops instead of
# repeating it up to `MAXIMUM_REPAIR` times.
MSG_REPAIR_STALLED = 'Input rejected: the same location failed again after it was repaired'

# Verdict for a repair that used up `MAXIMUM_REPAIR` rounds. A removal is real
# progress and can need one round per removed item, so the loop has to be able to
# run long; this is the outer bound that keeps a long input from running forever.
MSG_REPAIR_EXHAUSTED = 'Input rejected: too many repair cycles'

# Verdict for a model whose own code refuses the repaired object. `__post_init__`,
# a `dec_hook` or another validator runs after the repair wrote its value and
# raised, so the write is not what failed: rules only the model knows reject the
# result. The same repair can not change that, so the loop gives up at once.
MSG_STRUCT_DEFAULTS = 'Input rejected: validation failed on struct defaults'

# Verdicts for a unicode repair that ran out of rounds. Both are guards rather
# than expected outcomes: the repair rewrites every offending string in one pass,
# so a second round normally succeeds.
MSG_UNICODE_ENCODE_FAILED = 'Input rejected: failed to solve UnicodeEncodeError'
MSG_UNICODE_DECODE_FAILED = 'Input rejected: failed to solve UnicodeDecodeError'

# Shared utf8_error type for public repair API
T_utf8_error = Literal['strict', 'replace', 'ignore']

# Payload types accepted by the loaders, msgspec takes any bytes-like object
T_json_data = Union[bytes, bytearray, memoryview, str]
T_msgpack_data = Union[bytes, bytearray, memoryview]

# Type of the NODEFAULT sentinel. msgspec does not export the class, so it is
# taken from the sentinel. The *_with_error families return it in place of the
# object or the error that does not exist.
T_NODEFAULT = type(NODEFAULT)


# StrEnum is introduced in py3.11
class ErrorType(str, Enum):
    """
    An enumeration of all possible `ValidationError` forms from msgspec,
    grouped by the literal error message format.

    Each member documents the error format, provides an example, and explains
    the various conditions that can trigger it. The placeholder `<Path>`
    represents a JSONPath-like string (e.g., "$.field") indicating the
    error's location.

    Note that when extracting error formats from msgspec source code, it must
    be exactly matched, e.g. there might be error message like:
    "Expected str ..." and "Expected `str`"
    """

    def __repr__(self):
        return f'<{self.__class__.__name__}.{self.name}>'

    # ======================================================================
    # Group 1: Type Mismatch Errors
    # ======================================================================

    TYPE_MISMATCH = "TYPE_MISMATCH"
    """
    Format: "Expected `<A>`, got `<B>` - at <Path>"

    This is the most common category of error, triggered when a decoded value's
    type is incompatible with the expected schema type.
    Note that if <path> is root, " - at <path>" won't be shown

    Examples:
    - "Expected `int`, got `str` - at `$.age`"
    - "Expected `str`, got `int` - at $.name"
    - "Expected `MyCustomClass`, got `str` - at `$.custom_field`"
    - "Expected `int`, got `str` - at `$.type`" (for tagged unions)

    Triggered by:
    1.  **General Mismatch**: A decoded value's basic type (str, int, list, etc.)
        doesn't match the target Python type.
    2.  **MsgPack-Specific Mismatch**: A msgpack-encoded value (e.g., a msgpack int)
        cannot be coerced into the target Python type (e.g., str).
    3.  **Custom Type Mismatch**: A `dec_hook` returns an object that is not an
        instance of the expected custom type.
    4.  **Tag Type Mismatch**: The tag field in a tagged union has an incorrect
        type (e.g., an `int` was found when a `str` was expected).
    5.  **Bool Literal Mismatch**: (msgspec >= 0.22.0) A `Literal[True]` /
        `Literal[False]` target receives a non-bool value, the expected type is
        named `bool` (see INVALID_ENUM_VALUE for the opposite bool).

    === Changed in 0.22.0 ===
    A `msgspec.Raw` target is named `raw` instead of the misleading `any`:
    - "Expected `raw`, got `int` - at `$.payload`"  (convert / yaml.decode / toml.decode)
    Before 0.22.0 a required `Raw` field of a TypedDict, or a `Raw` field with a
    `default_factory` on a dataclass / attrs class, reported an empty type name:
    - "Expected ``, got `int` - at `$.payload`"
    """

    TOKEN_TYPE_MISMATCH = "TOKEN_TYPE_MISMATCH"
    """
    Format: "Expected `<type>` - at <Path>"

    A type mismatch where the decoder encounters a syntactically valid JSON
    token of the wrong type at the current decode position, but the actual
    token type cannot be included in the error message because the token was
    skipped (via ``json_skip``) rather than fully decoded. This always lacks
    the ", got `<B>`" portion that distinguishes it from TYPE_MISMATCH.

    Examples:
    - "Expected `str` - at `$.kind`" (JSON: tag field value is non-string)
    - "Expected `int` - at `$.kind`" (JSON: tag field value is non-int)
    - "Expected `str` - at `key` in `$`" (convert: dict key is non-string)

    Triggered by:
    1.  **Tag Value Mismatch** (JSON): The tag field value in a tagged union
        has the wrong JSON token type (e.g., a number where a string tag
        is expected, or vice versa).
    2.  **Map Key Mismatch** (convert): A dict key in `msgspec.convert()` or
        equivalent path is not a string — the target type (Struct, TypedDict,
        or dataclass) only has string field names, so non-string keys cannot
        be matched.
    3.  **Token Type Mismatch** (JSON): The decoder expects an ``int`` or
        ``str`` at the current JSON decode position, but the next JSON token
        has a different type. The token is identified by peeking its first
        character and skipped with ``json_skip`` before the error is raised.
    """

    UNHASHABLE_VALUE = "UNHASHABLE_VALUE"
    """
    Format: "Expected a hashable value, got `<type>` - at <Path>"

    === Added in 0.23.0 ===
    Examples:
    - "Expected a hashable value, got `list` - at `$[0]`"
      (a JSON array item decoded into a `set`)
    - "Expected a hashable value, got `dict` - at `$[0]`"
      (a JSON object item decoded into a `set`)
    - "Expected a hashable value, got `list` - at `key` in `$`"
      (convert: a mapping key converted to `list`)

    Triggered by:
    1.  **Set Item**: An item of a `set` / `frozenset` target can not be hashed,
        in both the JSON and the MessagePack decoder and in `msgspec.convert()`.
        The message names the type of the item, never the target type.
    2.  **Converted Key**: A key `msgspec.convert()` produced for a `dict`
        target is not hashable, e.g. a tuple key converted to `list[int]`.

    Before 0.23.0 both cases leaked a bare `TypeError` from `PySet_Add` /
    `PyDict_SetItem`, which is neither a `ValidationError` nor a
    `DecodeError`.
    """

    # ======================================================================
    # Group 2: Structural Errors (Format: "Object ... <field_name> ...")
    # ======================================================================

    MISSING_FIELD = "MISSING_FIELD"
    """
    Format: "Object missing required field `<field_name>` - at `<Path>`"
    Example: "Object missing required field `id`"
    Triggered by: A Struct, TypedDict, or dataclass is missing a required field
                 that has no default value.
    """

    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    """
    Format: "Object contains unknown field `<field_name>` - at `<Path>`"
    Example: "Object contains unknown field 'favorite_color' - at `$`"
    Triggered by: Decoding a Struct with `forbid_unknown_fields=True` and encountering
                 a field in the message that is not defined on the struct.
    """

    # ======================================================================
    # Group 3: Constraint and Length Errors
    # ======================================================================

    ARRAY_LENGTH_CONSTRAINT = "ARRAY_LENGTH_CONSTRAINT"
    """
    Format: "Expected `array` of at (least|most) length <expected>, got <actual>[ - at <Path>]"
            "Expected `array` of length <min> to <max>, got <actual>[ - at <Path>]"
            "Expected `array` of length <expected>[ - at <Path>]"
    Example: "Expected `array` of length 2, got 3 - at $.coordinates"
    Triggered by: Decoding a fixed-size tuple (e.g., tuple[int, int]) or a NamedTuple,
                 and the array in the message has a different number of elements.

    === Added in 0.19.0 ===
    Format: "Expected `array` of at most length <expected>" (without path suffix)
    Example: "Expected `array` of at most length 2" (msgspec bug: path suffix omitted)
    Triggered by:
         Note: the variant without "- at <Path>" is a known msgspec bug
         (missing %U format specifier) where the error location is lost.
    """

    OBJECT_LENGTH_CONSTRAINT = "OBJECT_LENGTH_CONSTRAINT"
    """
    Format: "Expected `object` of length <op> <value> - at <Path>"
    Example: "Expected `object` of length >= 1 - at $.metadata"
    Triggered by: A dictionary-like object (`dict`, `TypedDict`, `Struct`) violates
                 a `min_length` or `max_length` constraint defined in a `Meta` object.
                 Note: "object" here is JSON/MsgPack terminology for a key-value map.
    """

    LENGTH_CONSTRAINT = "LENGTH_CONSTRAINT"
    """
    Format: "Expected `<type>` of length <op> <value> - at <Path>"
    Example: "Expected `str` of length <= 32 - at $.name"
    Triggered by: A variable-length sequence (`list`, `set`, `frozenset`) or a sized
                 scalar (`str`, `bytes`) violates a `min_length` or `max_length`
                 constraint defined in a `Meta` object.
    """

    PATTERN_CONSTRAINT = "PATTERN_CONSTRAINT"
    """
    Format: "Expected `str` matching regex <pattern> - at <Path>"
    Example: "Expected `str` matching regex '\\d{4}-\\d{2}-\\d{2}' - at $.date_str"
    Triggered by: A string value does not match the regex `pattern` constraint from
                 a `Meta` object.
    """

    NUMERIC_CONSTRAINT = "NUMERIC_CONSTRAINT"
    """
    Format: "Expected `<type>` <op> <value> - at <Path>"
            "Expected `<type>` that's a multiple of <value> - at <Path>"
    Example: "Expected `int` >= 0 - at $.age"
             "Expected `int` that's a multiple of 6"
    Triggered by: A numeric value violates a constraint from a `Meta` object (e.g.,
                 ge, lt, multiple_of).
    """

    TIMEZONE_CONSTRAINT = "TIMEZONE_CONSTRAINT"
    """
    Format: "Expected `datetime` with (a|no) timezone component - at <Path>"
            "Expected `time` with (a|no) timezone component - at <Path>"
    Triggered by: A datetime/time object does not satisfy the `tz=True` (aware) or
                 `tz=False` (naive) constraint from a `Meta` object.
    """

    # ======================================================================
    # Group 4: Invalid Value Errors
    # ======================================================================

    INVALID_ENUM_VALUE = "INVALID_ENUM_VALUE"
    """
    Format: "Invalid enum value <value> - at <Path>"
    Example: "Invalid enum value 'admin' - at $.role"
    Triggered by: A value that is not a valid member of the target `Enum` or
                 `Literal` type. The <value> is formatted with repr(), so a str
                 value is quoted and a bool value is not.

    === Added in 0.22.0 ===
    Format: "Invalid enum value True - at <Path>"
            "Invalid enum value False - at <Path>"
    Example: "Invalid enum value False - at `$.enabled`"  (Literal[True] given false)
    Triggered by: A bool literal type (`Literal[True]` / `Literal[False]`) receives
                 the opposite JSON / MessagePack / Python bool.
    """

    INVALID_TAG_VALUE = "INVALID_TAG_VALUE"
    """
    Format: "Invalid value <value>" or "Invalid value `<value>`" - at <Path>
    Example: "Invalid value 3 - at $.type"
    Triggered by: (Tagged Unions) The tag field's type is correct (e.g., str, int),
                 but its specific value does not match any of the expected tag
                 values for the types in the union.
    """

    INVALID_DATETIME = "INVALID_DATETIME"
    """
    Format: "Invalid RFC3339 encoded datetime - at <Path>"
    Example: "Invalid RFC3339 encoded datetime - at $.timestamp"
    Triggered by: A string intended for a `datetime.datetime` type is malformed.
    """

    INVALID_DATE = "INVALID_DATE"
    """
    Format: "Invalid RFC3339 encoded date - at <Path>"
    Example: "Invalid RFC3339 encoded date - at $.birth_date"
    Triggered by: A string intended for a `datetime.date` type is malformed.
    """

    INVALID_TIME = "INVALID_TIME"
    """
    Format: "Invalid RFC3339 encoded time - at <Path>"
    Example: "Invalid RFC3339 encoded time - at $.event_time"
    Triggered by: A string intended for a `datetime.time` type is malformed.
    """

    INVALID_DURATION = "INVALID_DURATION"
    """
    Format: "Invalid ISO8601 duration - at <Path>"
    Example: "Invalid ISO8601 duration - at $.period"
    Triggered by: A string intended for a `datetime.timedelta` type is malformed.
    """

    UNSUPPORTED_DURATION_UNITS = "UNSUPPORTED_DURATION_UNITS"
    """
    Format: "Only units 'D', 'H', 'M', and 'S' are supported when parsing ISO8601 durations - at <Path>"
    Triggered by: An ISO8601 duration string contains unsupported units like
                 'W' (weeks) or 'Y' (years).
    """

    INVALID_MSGPACK_TIMESTAMP = "INVALID_MSGPACK_TIMESTAMP"
    """
    Format: "Invalid MessagePack timestamp[: nanoseconds out of range] - at <Path>"
    Triggered by: (MsgPack only) A MessagePack extension with type code -1
                 (timestamp) is malformed due to incorrect data length or an
                 out-of-bounds nanosecond value.
    """

    INVALID_UUID = "INVALID_UUID"
    """
    Format: "Invalid UUID - at <Path>"
            "Invalid UUID bytes - at <Path>"
    Triggered by: A string or byte sequence intended for a UUID type is malformed.
    """

    INVALID_BASE64_STRING = "INVALID_BASE64_STRING"
    """
    Format: "Invalid base64 encoded string - at <Path>"
    Triggered by: A string intended for a bytes/bytearray/memoryview type is not
                 valid base64.
    """

    INVALID_DECIMAL_STRING = "INVALID_DECIMAL_STRING"
    """
    Format: "Invalid decimal string - at <Path>"
    Triggered by: A string intended for a `decimal.Decimal` type cannot be parsed.
    """

    INVALID_EPOCH_TIMESTAMP = "INVALID_EPOCH_TIMESTAMP"
    """
    Format: "Invalid epoch timestamp - at <Path>"
    Triggered by: A non-finite float (inf, -inf, nan) is being decoded as
                 a datetime object.
    """

    # ======================================================================
    # Group 5: Out of Range Errors
    # ======================================================================

    TIMESTAMP_OUT_OF_RANGE = "TIMESTAMP_OUT_OF_RANGE"
    """
    Format: "Timestamp is out of range - at <Path>"
    Triggered by: A numeric or string value that represents a datetime outside the
                 range supported by Python's `datetime` object.
    """

    DURATION_OUT_OF_RANGE = "DURATION_OUT_OF_RANGE"
    """
    Format: "Duration is out of range - at <Path>"
    Triggered by: A numeric or string value that represents a duration outside the
                 range supported by Python's `timedelta` object.
    """

    INTEGER_OUT_OF_RANGE = "INTEGER_OUT_OF_RANGE"
    """
    Format: "Integer value out of range - at <Path>"
    Triggered by: A string representing an integer is too large to be processed
                 (e.g., has more than 4300 digits).
    """

    NUMBER_OUT_OF_RANGE = "NUMBER_OUT_OF_RANGE"
    """
    Format: "Number out of range - at <Path>"
    Triggered by: A string representing a number (int or float) is outside the
                 range of a `double` precision float.

    === Added in 0.22.0 ===
    Triggered by: `msgspec.convert()` of an `int` that is too large for a `float`
                 target, e.g. `msgspec.convert(10**400, type=float)`.
                 Before 0.22.0 this leaked a `SystemError` instead.
    """

    # ======================================================================
    # Group 6: Wrapped Errors
    # ======================================================================

    WRAPPED_ERROR = "WRAPPED_ERROR"
    """
    Format: "<Original Error Message> - at <Path>"
    Example: "passwords cannot be the same - at $"
    Triggered by: `msgspec` catches a `TypeError` or `ValueError` from user code
                 (e.g., in a `dec_hook`, `__post_init__`, or a custom type's
                 `__init__`) and wraps it in a `ValidationError`.

    Detected by the exception cause: `ms_maybe_wrap_validation_error()` sets the
    original exception as `__cause__`, so `parse_msgspec_error()` reads this
    type from the exception object. The wrapped message is the user's own text
    and is never classified by its shape, whatever it looks like.
    """

    UNICODE_DECODE_ERROR = 'UNICODE_DECODE_ERROR'
    """
    Our custom error type to wrap a codec error from bad unicode in the input.
    Format: '<codec>' codec can't decode byte <byte>...
    Format: '<codec>' codec can't encode character <char>...
    Example:
    - 'utf-8' codec can't decode byte {byte} in position {position}: invalid start byte
    - 'utf-8' codec can't decode byte {byte} in position {position}: invalid continuation byte
    - 'utf-8' codec can't decode bytes in position {position1}-{position2}: unexpected end of data
    - 'utf-8' codec can't decode bytes in position {position1}-{position2}: surrogates not allowed
    - 'utf-8' codec can't encode character {char} in position {position}: surrogates not allowed
    Triggered by:
    - Invalid unicode in bytes
    - A str payload holding a lone surrogate, msgspec encodes the payload to
      utf-8 before parsing it, so the resulting UnicodeEncodeError is the same
      bad-input class as an invalid utf-8 byte sequence

    === Changed in 0.23.0 ===
    Format: "Invalid UTF-8 encoded string"
    The JSON and MessagePack decoders report an invalid utf-8 byte inside a
    string value or a string key as a `DecodeError` holding this fixed text, so
    the codec name, the offending byte and its position are gone from the
    message. An untyped decode reports it too, it reads every string the payload
    holds. A bad byte outside a string is still a syntax error, and a MessagePack
    `bin` / `ext` payload is bytes, so it is never decoded as text. The word
    `utf-8` is upper case there, unlike the codec text below.
    `msgspec.toml.decode()` still reports the codec text: it decodes the payload
    in Python before parsing, and msgspec wraps the resulting
    `UnicodeDecodeError` in a `DecodeError` whose message is unchanged.
    """

    JSON_MALFORMED = "JSON_MALFORMED"
    """
    Format: "JSON is malformed: <reason> (byte <pos>)"

    Raised as `DecodeError` when the input is syntactically invalid JSON.
    The `<reason>` is one of the error messages below; `<pos>` is the
    byte offset where the error was detected.

    Reasons:
    - invalid character
    - trailing characters
    - expected ',' or ']'
    - expected ',' or '}'
    - expected ':'
    - expected '"'
    - trailing comma in array
    - trailing comma in object
    - object keys must be strings
    - invalid number
    - invalid escape character in string
    - invalid character in unicode escape
    - invalid utf-16 surrogate pair
    - unexpected end of hex escape
    - unexpected end of escaped utf-16 surrogate pair
    - invalid escaped character

    Triggered by: Any JSON text that does not conform to the JSON grammar.
    """

    MSGPACK_MALFORMED = "MSGPACK_MALFORMED"
    """
    Format: "MessagePack data is malformed: <reason> (byte <pos>)"

    Raised as `DecodeError` when the input is syntactically invalid MsgPack.

    Reasons:
    - trailing characters (byte <pos>)
    - invalid opcode '\\x<XX>' (byte <pos>)
    - map keys must be hashable (byte <pos>)  (msgspec >= 0.22.0)

    Triggered by: Any MsgPack data that does not conform to the MessagePack
                 binary format, e.g. trailing bytes after a complete message,
                 an unrecognized opcode, or a map key that decodes to an
                 unhashable object (e.g. a map used as a map key).
    """

    DATA_TRUNCATED = "DATA_TRUNCATED"
    """
    Format: "Input data was truncated"

    Raised as `DecodeError` when the input ends unexpectedly before
    the full message can be parsed. Both JSON and MessagePack decoders
    can produce this error, and the message is identical for both.

    Example:
    - JSON: ``msgspec.json.decode(b'{"a": 1', type=object)``
    - MsgPack: ``msgspec.msgpack.decode(b'\\xda\\x00\\x05', type=object)``

    Triggered by:
    1. JSON input that ends mid-token (unclosed braces/brackets/strings).
    2. MessagePack input with an incomplete opcode or payload.
    """

    ENCODE_ERROR = "ENCODE_ERROR"
    """
    Format: "Can't encode <obj> longer than 2**32 - 1"

    Raised as `EncodeError` when an object is too large to be encoded
    in the MessagePack format (MsgPack's 32-bit length limit).

    Examples:
    - "Can't encode strings longer than 2**32 - 1"
    - "Can't encode bytes-like objects longer than 2**32 - 1"
    - "Can't encode arrays longer than 2**32 - 1"
    - "Can't encode maps longer than 2**32 - 1"
    - "Can't encode Ext objects with data longer than 2**32 - 1"

    Triggered by: Encoding a string, bytes, array, map, or Ext object
                 whose length exceeds 2**32 - 1 (MsgPack 32-bit limit).
    """

    INPUT_REJECTED = "INPUT_REJECTED"
    """
    Internal error type used by ``msgspecerror`` — never raised by msgspec
    itself.

    Emitted by the repair loop when it can not repair the input, or can not
    judge it at all. A location that fails again after it was repaired ends the
    loop, and ``MAXIMUM_REPAIR`` caps the total, so an input that keeps
    producing new errors can not keep a worker busy.

    Note:
        This is an ``msgspecerror``-internal type. It does not correspond
        to any msgspec ``ValidationError`` message.

    Format: "Input rejected: too many repair cycles"
    Triggered by: input repaired >100 times, but still fails

    Format: "Input rejected: the same location failed again after it was repaired"
    Triggered by: a repair wrote a value that passed validation into one location,
        and the next round reported the same error at that same location. The
        write can not be what the error is about, so the loop stops there.

    Format: "Input rejected: validation failed on struct defaults"
    Triggered by: Usually because struct definition mistake:
        __post_init__, dec_hook, etc, have conflicts with field defaults.
        e.g. field struct writes `amount: int = 0`,
        but __post_init__ checks `if self.amount < 1: raise ValueError`

    Format: "Input rejected: the error location conflicts with the model"
    Triggered by: An unknown-field location that names a key the model declares.

    Format: "Input rejected: failed to solve UnicodeEncodeError"
    Triggered by: A lone surrogate survived every round of the json repair.

    Format: "Input rejected: failed to solve UnicodeDecodeError"
    Triggered by: A msgpack payload stayed undecodable after every round.
    """
