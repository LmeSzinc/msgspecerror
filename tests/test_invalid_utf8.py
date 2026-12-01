"""
The invalid utf-8 verdict of a payload, and what the repair families do with it.

msgspec before 0.23.0 raised the `UnicodeDecodeError` of the codec itself, and
that exception carries the offending bytes and their position. From 0.23.0 the
JSON and MessagePack decoders raise a `DecodeError` holding the fixed text
`MSG_INVALID_UTF8` instead, so the type alone no longer says what failed.

The repair reads the verdict off the exception, so both shapes have to be
recognized, and a payload reporting the new shape has to be repaired exactly
like the old one.
"""
import msgspec
import pytest
from msgspec import Struct

from msgspecerror.const import MSG_INVALID_UTF8, MSGSPEC_0_23_PLUS, ErrorType
from msgspecerror.parse_error import is_invalid_utf8_decode_error
from msgspecerror.parse_msgpack import fixup_msgpack_unicode_slow
from msgspecerror.repair import load_json_with_default, load_msgpack_with_default

# `a` is an int and `b` holds one byte that is not utf-8
JSON_BAD_UTF8 = b'{"a": 1, "b": "x\xffy"}'
MSGPACK_BAD_UTF8 = b'\x82\xa1a\x01\xa1b\xa3x\xffy'


class Required(Struct):
    a: int
    b: str


class Defaults(Struct):
    a: int = 0
    b: str = ''


class TestIsInvalidUtf8DecodeError:
    """The 0.23.0 verdict is recognized by its text, and nothing else is."""

    def test_the_fixed_text_of_a_decode_error_is_recognized(self):
        assert is_invalid_utf8_decode_error(msgspec.DecodeError(MSG_INVALID_UTF8)) is True

    def test_a_codec_error_is_not_this_verdict(self):
        """Before 0.23.0 the codec raises, and that clause stays as it was."""
        error = UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte')
        assert is_invalid_utf8_decode_error(error) is False

    @pytest.mark.parametrize('message', [
        # another decode failure: the text alone must not be enough
        'JSON is malformed: trailing comma in array (byte 5)',
        'Input data was truncated',
        "MessagePack data is malformed: invalid opcode '\\xc1' (byte 0)",
        # the codec text `msgspec.toml.decode()` wraps in a DecodeError
        "'utf-8' codec can't decode byte 0xff in position 5: invalid start byte",
        # a message that is merely close
        'Invalid UTF-8 encoded',
        'invalid utf-8 encoded string',
        '',
    ])
    def test_another_decode_error_is_not(self, message):
        assert is_invalid_utf8_decode_error(msgspec.DecodeError(message)) is False

    def test_only_the_text_is_compared(self):
        """The type is the caller's business: it is the one that caught `DecodeError`."""
        assert is_invalid_utf8_decode_error(msgspec.ValidationError(MSG_INVALID_UTF8)) is True


class TestThePayloadShape:
    """The exception the installed msgspec reports for an invalid byte."""

    @pytest.mark.skipif(MSGSPEC_0_23_PLUS, reason='msgspec 0.23.0 reports a DecodeError')
    def test_the_codec_error_before_0_23(self):
        with pytest.raises(UnicodeDecodeError):
            msgspec.json.decode(JSON_BAD_UTF8, type=Required)
        with pytest.raises(UnicodeDecodeError):
            msgspec.msgpack.decode(MSGPACK_BAD_UTF8, type=Required)

    @pytest.mark.skipif(not MSGSPEC_0_23_PLUS, reason='before 0.23.0 the codec raises')
    def test_the_fixed_text_from_0_23(self):
        with pytest.raises(msgspec.DecodeError) as json_error:
            msgspec.json.decode(JSON_BAD_UTF8, type=Required)
        assert str(json_error.value) == MSG_INVALID_UTF8
        with pytest.raises(msgspec.DecodeError) as msgpack_error:
            msgspec.msgpack.decode(MSGPACK_BAD_UTF8, type=Required)
        assert str(msgpack_error.value) == MSG_INVALID_UTF8


class TestTheRepairFamily:
    """`utf8_error` repairs a payload that reports either shape."""

    def test_json_replace(self):
        result, errors = load_json_with_default(JSON_BAD_UTF8, Required, utf8_error='replace')

        assert result == Required(1, 'x\ufffdy')
        assert [error.type for error in errors] == [ErrorType.UNICODE_DECODE_ERROR]
        assert errors[0].loc == ('b',)

    def test_json_ignore(self):
        result, errors = load_json_with_default(JSON_BAD_UTF8, Required, utf8_error='ignore')

        assert result == Required(1, 'xy')
        assert errors == []

    def test_json_strict(self):
        """The caller asked for no rewrite, so the verdict is a root error."""
        result, errors = load_json_with_default(JSON_BAD_UTF8, Defaults, utf8_error='strict')

        assert result == Defaults()
        assert [error.type for error in errors] == [ErrorType.UNICODE_DECODE_ERROR]
        assert errors[0].loc == ()

    def test_msgpack_replace(self):
        result, errors = load_msgpack_with_default(MSGPACK_BAD_UTF8, Required, utf8_error='replace')

        assert result == Required(1, 'x\ufffdy')
        assert [error.type for error in errors] == [ErrorType.UNICODE_DECODE_ERROR]

    def test_msgpack_ignore(self):
        result, errors = load_msgpack_with_default(MSGPACK_BAD_UTF8, Required, utf8_error='ignore')

        assert result == Required(1, 'xy')
        # The msgpack family reports the rewrite it made, the json family reports
        # the U+FFFD it wrote instead: `ignore` writes no character, so it finds
        # none to report, while this one already holds the failure it repaired
        assert [error.type for error in errors] == [ErrorType.UNICODE_DECODE_ERROR]

    def test_msgpack_strict(self):
        result, errors = load_msgpack_with_default(MSGPACK_BAD_UTF8, Defaults, utf8_error='strict')

        assert result == Defaults()
        assert [error.type for error in errors] == [ErrorType.UNICODE_DECODE_ERROR]
        assert errors[0].loc == ()


class TestMsgpackRepairWithoutCodecDetail:
    """The slow walk repairs a failure that carries no bytes or position.

    The `DecodeError` msgspec 0.23.0 raises has no `object` / `start` / `end`, so
    the fast fixup can not locate the string, and the repair branches on that
    exception call `fixup_msgpack_unicode_slow()` themselves.
    """

    def test_the_walk_repairs_the_string(self):
        fixed = fixup_msgpack_unicode_slow(MSGPACK_BAD_UTF8, utf8_error='replace')

        assert msgspec.msgpack.decode(fixed) == {'a': 1, 'b': 'x\ufffdy'}

    def test_the_spans_are_collected(self):
        """A `msgspec.Raw` field is filled from this map, never from the repair."""
        spans = {}

        fixup_msgpack_unicode_slow(MSGPACK_BAD_UTF8, utf8_error='replace', spans=spans)

        assert spans == {'x\ufffdy': b'\xa3x\xffy'}
