"""The ten public entries against every `data` type, one class per entry.

The classes are in the order of the per-entry tables in
`doc/2026-12-05_input-type-mismatch-review.md` §3, and each class covers the
rows of its own table:

- 3.1 `load_json_with_error` / 3.4 `load_msgpack_with_error` - accepted payloads,
  unreadable data, a bad model, a decoder of the other format;
- 3.2 / 3.5 `*_with_error_detail` - the same, plus where the detail points;
- 3.3 / 3.6 `*_with_default` - the same, plus what the fallback answers;
- 3.7 / 3.8 / 3.9 `convert_*` - every object is data, and only a bad model or a
  bad option is a caller error;
- 3.10 `resolve_error` - the walk, the `from_attributes` guard and the
  `INPUT_REJECTED` verdict.

The contract is stated by the suffix, not by the `load_` / `convert_` prefix:
`*_with_error` answers with an error, `*_with_error_detail` answers with a
located error, `*_with_default` always answers with a result. A data type
msgspec can not read is a data error like a malformed payload, and `*_with_error`
has to report it instead of raising. A model or an option the caller got wrong
is not data, and keeps raising `TypeError`.

A cell that does not satisfy its contract yet is `xfail(strict=True)` with the
reason. Strict is what makes the marker temporary: the day the behaviour is
fixed the cell fails as an XPASS and the marker has to go. The `convert_*` cells
are only marked on a msgspec that refuses those objects, so the same file is
correct on every supported version.
"""

import array
import dataclasses
import datetime
import decimal
import enum
import io
import mmap
import pathlib
import uuid
from typing import Any, Literal

import msgspec
import pytest
from msgspec import NODEFAULT, UNSET, Meta, Raw, Struct
from typing_extensions import Annotated, NamedTuple, TypedDict

from msgspecerror import (
    ErrorInfo, ErrorInfoDetail, ErrorType, convert_with_default, convert_with_error, convert_with_error_detail,
    load_json_with_default, load_json_with_error, load_json_with_error_detail, load_msgpack_with_default,
    load_msgpack_with_error, load_msgpack_with_error_detail, parse_msgspec_error, resolve_error
)
import msgspecerror.const


# --- Models ---

class Rep(Struct):
    """Every field has a default, so a root fallback can always answer."""
    a: int = 0
    b: str = 'x'


class Req(Struct):
    """`a` is required, so a root fallback has no value to answer with."""
    a: int


class Doc(Struct):
    """Read by attribute name in the `from_attributes` cells."""
    upper: str = ''
    amount: int = 0


class RawReq(Struct):
    """A struct whose raw field makes the schema more than a list of names."""
    payload: Raw
    a: int = 0


class ArrRep(Struct, array_like=True):
    """An array-like struct is decoded from an array, not from a mapping."""
    a: int = 0


@dataclasses.dataclass
class DcRep:
    a: int = 0


class TdRep(TypedDict, total=False):
    a: int


class NamedRep(NamedTuple):
    a: int = 0


class Colour(enum.Enum):
    RED = 'red'


# --- Payloads ---
#
# One payload per outcome the loaders distinguish: a document that decodes, one
# that fails validation, and one that is not a document at all.

JSON_OK = b'{"a": 1}'
JSON_TYPE_ERROR = b'{"a": "bad"}'
JSON_MALFORMED = b'{"a": '

MSGPACK_OK = msgspec.msgpack.encode({'a': 1})
MSGPACK_TYPE_ERROR = msgspec.msgpack.encode({'a': 'bad'})
MSGPACK_MALFORMED = b'\xc1'

PAYLOAD_CASES = {
    'json': [('ok', JSON_OK), ('type-error', JSON_TYPE_ERROR), ('malformed', JSON_MALFORMED)],
    'msgpack': [('ok', MSGPACK_OK), ('type-error', MSGPACK_TYPE_ERROR), ('malformed', MSGPACK_MALFORMED)],
}
PAYLOAD_OK = {'json': JSON_OK, 'msgpack': MSGPACK_OK}


# --- The `data` types ---

class BytesSub(bytes):
    """A bytes subclass is a payload, msgspec reads the inherited buffer."""


class ByteArraySub(bytearray):
    """A bytearray subclass is a payload for the same reason."""


class StrSub(str):
    """A str subclass is not a payload, msgspec refuses it even for json."""


class LyingBytes(bytes):
    """
    A bytes subclass whose Python level API reports other bytes.

    The buffer protocol reads the bytes CPython holds, so neither `__len__` nor
    `__bytes__` nor `decode` can change what the decoder sees.
    """

    def __len__(self):
        return 0

    def __bytes__(self):
        return b'{"a": 999}'

    def decode(self, *args, **kwargs):
        return '{"a": 999}'


def _as_text(raw):
    """
    The payload as a `str`, which is how the json family carries the document.

    The json payloads in this file are ASCII, so the text is the very document.
    The msgpack family never reads a `str`, so there the escape only has to keep
    the verdict probe from raising.
    """
    return raw.decode('utf-8', 'backslashreplace')


def _mmap(raw):
    """A fresh anonymous mapping holding `raw`, from the start of the buffer."""
    buf = mmap.mmap(-1, len(raw))
    buf.write(raw)
    buf.seek(0)
    return buf


def _non_contiguous_view(raw):
    """A view with a stride of two, which no decoder can read."""
    return memoryview(raw + b' ')[::2]


def _released_view(raw):
    """A view that was released, so no bytes are behind it any more."""
    view = memoryview(raw)
    view.release()
    return view


class InputKind:
    """One `data` type, and the verdict msgspec gives it for each codec."""

    def __init__(self, key, make, json_verdict=None, msgpack_verdict=None):
        """
        Args:
            key (str): Identifier, used as the test id
            make (callable): Builds a fresh value from a payload of the codec
            json_verdict (type): Exception msgspec raises for this type, None
                when the json decoder takes it as a payload
            msgpack_verdict (type): The same for the msgpack decoder
        """
        self.key = key
        self.make = make
        self.json_verdict = json_verdict
        self.msgpack_verdict = msgpack_verdict

    def __repr__(self):
        return self.key

    def verdict(self, codec):
        """The exception this codec raises for the kind, or None when it reads it."""
        return self.json_verdict if codec == 'json' else self.msgpack_verdict


INPUT_KINDS = [
    InputKind('bytes', lambda raw: raw),
    InputKind('bytearray', bytearray),
    InputKind('memoryview', memoryview),
    InputKind('str', _as_text, msgpack_verdict=TypeError),
    InputKind('bytes-subclass', BytesSub),
    InputKind('bytearray-subclass', ByteArraySub),
    InputKind('str-subclass', lambda raw: StrSub(_as_text(raw)), TypeError, TypeError),
    InputKind('array', lambda raw: array.array('B', raw)),
    InputKind('mmap', _mmap),
    InputKind('raw', Raw),
    InputKind('view-non-contiguous', _non_contiguous_view, BufferError, BufferError),
    InputKind('view-released', _released_view, ValueError, ValueError),
    InputKind('range', lambda raw: range(3), TypeError, TypeError),
    InputKind('int', lambda raw: 0, TypeError, TypeError),
    InputKind('float', lambda raw: 0.5, TypeError, TypeError),
    InputKind('bool', lambda raw: True, TypeError, TypeError),
    InputKind('none', lambda raw: None, TypeError, TypeError),
    InputKind('list', lambda raw: [1, 2], TypeError, TypeError),
    InputKind('tuple', lambda raw: (1, 2), TypeError, TypeError),
    InputKind('set', lambda raw: {1, 2}, TypeError, TypeError),
    InputKind('dict', lambda raw: {'a': 1}, TypeError, TypeError),
    InputKind('path', lambda raw: pathlib.Path('payload'), TypeError, TypeError),
    InputKind('bytesio', lambda raw: io.BytesIO(raw), TypeError, TypeError),
    InputKind('object', lambda raw: object(), TypeError, TypeError),
]

KIND_IDS = [kind.key for kind in INPUT_KINDS]
BY_KIND = {kind.key: kind for kind in INPUT_KINDS}


def payload_kinds(codec):
    """The kinds this codec reads as a payload."""
    return [kind for kind in INPUT_KINDS if kind.verdict(codec) is None]


def refused_kinds(codec):
    """The kinds this codec refuses, whatever exception it uses to refuse them."""
    return [kind for kind in INPUT_KINDS if kind.verdict(codec) is not None]


# --- Entries ---

class Entry:
    """One public entry, the msgspec call it mirrors, and the family it belongs to."""

    def __init__(self, fn, codec, family):
        """
        Args:
            fn (callable): The public entry
            codec (str | None): 'json', 'msgpack', or None for a convert entry
            family (str): 'with_error', 'with_error_detail' or 'with_default'
        """
        self.fn = fn
        self.codec = codec
        self.family = family

    @property
    def name(self):
        return self.fn.__name__

    def __repr__(self):
        return self.name

    def payload(self, kind):
        """The value to hand this entry for one `data` kind."""
        if self.codec is None:
            return kind.make(JSON_OK)
        return kind.make(PAYLOAD_OK[self.codec])

    def msgspec_call(self, data, model):
        """The msgspec call this entry wraps, before this package sees anything."""
        if self.codec == 'json':
            return msgspec.json.decode(data, type=model)
        if self.codec == 'msgpack':
            return msgspec.msgpack.decode(data, type=model)
        return msgspec.convert(data, type=model)


LOAD_JSON_ERROR = Entry(load_json_with_error, 'json', 'with_error')
LOAD_JSON_DETAIL = Entry(load_json_with_error_detail, 'json', 'with_error_detail')
LOAD_JSON_DEFAULT = Entry(load_json_with_default, 'json', 'with_default')
LOAD_MSGPACK_ERROR = Entry(load_msgpack_with_error, 'msgpack', 'with_error')
LOAD_MSGPACK_DETAIL = Entry(load_msgpack_with_error_detail, 'msgpack', 'with_error_detail')
LOAD_MSGPACK_DEFAULT = Entry(load_msgpack_with_default, 'msgpack', 'with_default')
CONVERT_ERROR = Entry(convert_with_error, None, 'with_error')
CONVERT_DETAIL = Entry(convert_with_error_detail, None, 'with_error_detail')
CONVERT_DEFAULT = Entry(convert_with_default, None, 'with_default')

ENTRIES = [
    LOAD_JSON_ERROR, LOAD_JSON_DETAIL, LOAD_JSON_DEFAULT,
    LOAD_MSGPACK_ERROR, LOAD_MSGPACK_DETAIL, LOAD_MSGPACK_DEFAULT,
    CONVERT_ERROR, CONVERT_DETAIL, CONVERT_DEFAULT,
]

WITH_DEFAULT = 'with_default'


# --- Caller mistakes, which stay raised ---

BAD_MODELS = [
    ('unsupported-typehint', list[int, str]),
    ('not-a-type', 12345),
    ('name-instead-of-type', 'int'),
    ('instance-instead-of-type', object()),
]
BAD_MODEL_IDS = [label for label, _ in BAD_MODELS]

BAD_OPTIONS = [
    ('dec-hook-not-callable', {'dec_hook': 123}),
    ('builtin-types-not-iterable', {'builtin_types': 5}),
]
BAD_OPTION_IDS = [label for label, _ in BAD_OPTIONS]

CROSS_FORMAT = {
    'json': msgspec.msgpack.Decoder(Rep),
    'msgpack': msgspec.json.Decoder(Rep),
}


# --- Helpers ---

def _answer(entry, data, model, **kwargs):
    """
    Run one entry and describe its answer in a form that compares across types.

    Args:
        entry (Entry): The entry to run
        data (Any): The value to hand it
        model (type): The target type
        **kwargs: Extra keyword arguments for the entry

    Returns:
        tuple: (verdict, result, errors). `verdict` is 'ok', 'error' or 'raised';
            for 'raised', `result` is the exception class name and `errors` holds
            its text. `errors` is a tuple in every family.
    """
    try:
        if entry.family == WITH_DEFAULT:
            result, errors = entry.fn(data, model, **kwargs)
            return ('error' if result is NODEFAULT else 'ok'), result, tuple(errors)
        result, error = entry.fn(data, model, **kwargs)
        return ('error' if result is NODEFAULT else 'ok'), result, (() if error is NODEFAULT else (error,))
    except Exception as e:
        return 'raised', type(e).__name__, (str(e),)


def _answered(entry, data, model, **kwargs):
    """
    Run one entry that has to answer instead of raising.

    Args:
        entry (Entry): The entry to run
        data (Any): The value to hand it
        model (type): The target type
        **kwargs: Extra keyword arguments for the entry

    Returns:
        tuple: (result, errors), `errors` is a tuple in every family
    """
    verdict, result, errors = _answer(entry, data, model, **kwargs)
    if verdict == 'raised':
        pytest.fail(f'{entry.name}({type(data).__name__}) raised {result}: {errors[0]}')
    return result, errors


def _assert_root_rejection(error):
    """
    A data type the decoder can not read is one root error, and it located nothing.

    The type is the verdict this package uses for input it can not judge at all,
    and a detail says the walk confirmed no path and no value.
    """
    assert error.loc == ()
    assert error.type is ErrorType.INPUT_REJECTED
    if isinstance(error, ErrorInfoDetail):
        assert error.loc_resolved is False
        assert error.error_value is UNSET
        assert error.error_value_resolved is False


def _msgspec_answer(entry, data, model):
    """
    What msgspec itself answers for the call the entry wraps.

    A rejection of the data (`DecodeError`) is an answer this package has to
    report. A `TypeError` / `BufferError` / plain `ValueError` is msgspec failing
    to read the value at all; the entry has to report that too, as a root error.

    Args:
        entry (Entry): The entry whose msgspec call to run
        data (Any): The value to hand it
        model (type): The target type

    Returns:
        tuple: ('ok', value), ('error', exception) or ('raised', exception)
    """
    try:
        return 'ok', entry.msgspec_call(data, model)
    except msgspec.DecodeError as e:
        return 'error', e
    except Exception as e:
        return 'raised', e


def _convert_refuses(kind):
    """Whether msgspec.convert itself raises for this object on this build."""
    try:
        msgspec.convert(kind.make(JSON_OK), type=Rep)
    except TypeError:
        return True
    except Exception:
        return False
    return False


def _xfail(kinds, reason):
    """Params for a family of cells that does not satisfy its contract yet."""
    return [pytest.param(kind, id=kind.key, marks=pytest.mark.xfail(strict=True, reason=reason)) for kind in kinds]


def _convert_params():
    """Params for the convert entries: a cell is xfail only where msgspec refuses it."""
    return [
        pytest.param(
            kind, id=kind.key,
            marks=pytest.mark.xfail(
                strict=True, reason='msgspec.convert raises for this object here, the entry must answer')
            if _convert_refuses(kind) else ())
        for kind in INPUT_KINDS
    ]


def _assert_unreadable_data(entry, kind, model, expected_default):
    """One data type msgspec can not read comes back as a root error, not a raise."""
    result, errors = _answered(entry, kind.make(PAYLOAD_OK[entry.codec]), model)

    assert len(errors) == 1, (entry.name, kind.key, errors)
    _assert_root_rejection(errors[0])
    if entry.family == WITH_DEFAULT:
        assert result is expected_default or result == expected_default, (entry.name, kind.key, result)
    else:
        assert result is NODEFAULT, (entry.name, kind.key, result)


def _assert_follows_msgspec(entry, kind, model, expected_default):
    """One convert cell answers what msgspec.convert answers, in the shape of its family."""
    data = entry.payload(kind)
    verdict, value = _msgspec_answer(entry, data, model)
    got, errors = _answered(entry, data, model)

    if verdict == 'ok':
        assert got == value, (entry.name, kind.key, got, value)
        assert errors == (), (entry.name, kind.key, errors)
        return

    error = value
    expected = parse_msgspec_error(error)
    if entry.family == WITH_DEFAULT:
        assert got is expected_default or got == expected_default, (entry.name, kind.key, got)
    else:
        assert got is NODEFAULT, (entry.name, kind.key, got)

    assert len(errors) == 1, (entry.name, kind.key, errors)
    reported = errors[0]
    assert reported.msg == str(error), (entry.name, kind.key, reported.msg)
    assert reported.loc == expected.loc, (entry.name, kind.key, reported.loc, expected.loc)
    if verdict == 'raised' and getattr(error, '__cause__', None) is None:
        _assert_root_rejection(reported)


def _reads_as_an_object(data):
    """
    Whether msgspec itself can read `data` as a source object.

    Only the root rejection means there is no object to read: a failure at a
    field means the field was read and only its value was wrong, and a
    `TypeError` is msgspec failing to index the object at all.
    """
    try:
        msgspec.convert(data, type=Doc, from_attributes=True)
    except msgspec.ValidationError as e:
        return not str(e).startswith('Expected `object`, got')
    except TypeError:
        return False
    return True


# --- 3.1 load_json_with_error ---

class TestLoadJsonWithError:
    """§3.1: a json decode, answering with the first error."""

    ENTRY = LOAD_JSON_ERROR

    @pytest.mark.parametrize(
        'kind', payload_kinds('json'), ids=[kind.key for kind in payload_kinds('json')]
    )
    @pytest.mark.parametrize(
        'name,raw', PAYLOAD_CASES['json'], ids=[name for name, _ in PAYLOAD_CASES['json']]
    )
    def test_an_accepted_payload_matches_plain_bytes(self, kind, name, raw):
        expected = _answer(self.ENTRY, raw, Rep)
        assert expected[0] != 'raised', (name, expected)
        assert _answer(self.ENTRY, kind.make(raw), Rep) == expected, (kind.key, name)

    @pytest.mark.parametrize(
        'kind', _xfail(
            refused_kinds('json'), 'a data type the decoder can not read must come back as a root error, not raise')
    )
    def test_an_unreadable_data_type_is_a_root_error(self, kind):
        _assert_unreadable_data(self.ENTRY, kind, Rep, NODEFAULT)

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(JSON_OK, model)

    def test_a_bad_model_wins_over_bad_data(self):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(42, list[int, str])

    def test_a_decoder_of_the_other_format_raises(self):
        with pytest.raises(TypeError, match=r'load_json_with_error\(\).*json'):
            self.ENTRY.fn(JSON_OK, CROSS_FORMAT['json'])


# --- 3.2 load_json_with_error_detail ---

class TestLoadJsonWithErrorDetail:
    """§3.2: the same decode, plus a located error."""

    ENTRY = LOAD_JSON_DETAIL

    @pytest.mark.parametrize(
        'kind', payload_kinds('json'), ids=[kind.key for kind in payload_kinds('json')]
    )
    @pytest.mark.parametrize(
        'name,raw', PAYLOAD_CASES['json'], ids=[name for name, _ in PAYLOAD_CASES['json']]
    )
    def test_an_accepted_payload_matches_plain_bytes(self, kind, name, raw):
        expected = _answer(self.ENTRY, raw, Rep)
        assert expected[0] != 'raised', (name, expected)
        assert _answer(self.ENTRY, kind.make(raw), Rep) == expected, (kind.key, name)

    def test_a_nested_error_keeps_its_path(self):
        result, errors = _answered(self.ENTRY, JSON_TYPE_ERROR, Rep)

        assert result is NODEFAULT
        assert errors[0].loc == ('a',)
        assert errors[0].loc_resolved is True
        assert errors[0].error_value == 'bad'
        assert errors[0].error_value_resolved is True

    def test_a_root_mismatch_carries_the_whole_document(self):
        result, errors = _answered(self.ENTRY, b'42', Rep)

        assert result is NODEFAULT
        assert errors[0].loc == ()
        assert errors[0].loc_resolved is True
        assert errors[0].error_value == 42
        assert errors[0].error_value_resolved is True

    def test_a_malformed_payload_confirms_nothing(self):
        result, errors = _answered(self.ENTRY, JSON_MALFORMED, Rep)

        assert result is NODEFAULT
        assert errors[0].loc == ()
        assert errors[0].loc_resolved is False
        assert errors[0].error_value is UNSET
        assert errors[0].error_value_resolved is False

    @pytest.mark.parametrize(
        'kind', _xfail(
            refused_kinds('json'), 'a data type the decoder can not read must come back as a root error, not raise')
    )
    def test_an_unreadable_data_type_is_a_root_error(self, kind):
        _assert_unreadable_data(self.ENTRY, kind, Rep, NODEFAULT)

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(JSON_OK, model)

    def test_a_decoder_of_the_other_format_raises(self):
        with pytest.raises(TypeError, match=r'load_json_with_error_detail\(\).*json'):
            self.ENTRY.fn(JSON_OK, CROSS_FORMAT['json'])


# --- 3.3 load_json_with_default ---

class TestLoadJsonWithDefault:
    """§3.3: repair or fall back, so a caller always gets an answer."""

    ENTRY = LOAD_JSON_DEFAULT

    @pytest.mark.parametrize(
        'kind', payload_kinds('json'), ids=[kind.key for kind in payload_kinds('json')]
    )
    @pytest.mark.parametrize(
        'name,raw', PAYLOAD_CASES['json'], ids=[name for name, _ in PAYLOAD_CASES['json']]
    )
    def test_an_accepted_payload_matches_plain_bytes(self, kind, name, raw):
        expected = _answer(self.ENTRY, raw, Rep)
        assert expected[0] != 'raised', (name, expected)
        assert _answer(self.ENTRY, kind.make(raw), Rep) == expected, (kind.key, name)

    def test_a_repairable_error_returns_a_result_and_the_errors(self):
        result, errors = _answered(self.ENTRY, JSON_TYPE_ERROR, Rep)

        assert result == Rep()
        assert [error.loc for error in errors] == [('a',)]
        assert [error.type for error in errors] == [ErrorType.TYPE_MISMATCH]

    def test_a_required_field_model_answers_with_noddefault(self):
        """The root fallback has no value for a required field, and says so."""
        result, errors = _answered(self.ENTRY, JSON_MALFORMED, Req)

        assert result is NODEFAULT
        assert len(errors) == 1
        assert errors[0].type is ErrorType.DATA_TRUNCATED
        assert errors[0].loc_resolved is False

    @pytest.mark.parametrize(
        'kind', _xfail(
            refused_kinds('json'), 'a data type the decoder can not read must fall back, not raise')
    )
    @pytest.mark.parametrize('model,expected', [(Rep, Rep()), (Req, NODEFAULT)], ids=['all-defaults', 'required'])
    def test_an_unreadable_data_type_is_a_root_error(self, kind, model, expected):
        _assert_unreadable_data(self.ENTRY, kind, model, expected)

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(JSON_OK, model)

    def test_a_decoder_of_the_other_format_raises(self):
        with pytest.raises(TypeError, match=r'load_json_with_default\(\).*json'):
            self.ENTRY.fn(JSON_OK, CROSS_FORMAT['json'])


# --- 3.4 load_msgpack_with_error ---

class TestLoadMsgpackWithError:
    """§3.4: a msgpack decode, answering with the first error. `str` is not a payload."""

    ENTRY = LOAD_MSGPACK_ERROR

    @pytest.mark.parametrize(
        'kind', payload_kinds('msgpack'), ids=[kind.key for kind in payload_kinds('msgpack')]
    )
    @pytest.mark.parametrize(
        'name,raw', PAYLOAD_CASES['msgpack'], ids=[name for name, _ in PAYLOAD_CASES['msgpack']]
    )
    def test_an_accepted_payload_matches_plain_bytes(self, kind, name, raw):
        expected = _answer(self.ENTRY, raw, Rep)
        assert expected[0] != 'raised', (name, expected)
        assert _answer(self.ENTRY, kind.make(raw), Rep) == expected, (kind.key, name)

    @pytest.mark.parametrize(
        'kind', _xfail(
            refused_kinds('msgpack'), 'a data type the decoder can not read must come back as a root error, not raise')
    )
    def test_an_unreadable_data_type_is_a_root_error(self, kind):
        _assert_unreadable_data(self.ENTRY, kind, Rep, NODEFAULT)

    @pytest.mark.xfail(
        strict=True, reason='a str payload must come back as a root error, not raise')
    def test_a_str_payload_is_a_root_error(self):
        """The case the review started from: `str` is bytes-like nowhere but json."""
        _assert_unreadable_data(self.ENTRY, BY_KIND['str'], Rep, NODEFAULT)

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(MSGPACK_OK, model)

    def test_a_decoder_of_the_other_format_raises(self):
        with pytest.raises(TypeError, match=r'load_msgpack_with_error\(\).*msgpack'):
            self.ENTRY.fn(MSGPACK_OK, CROSS_FORMAT['msgpack'])


# --- 3.5 load_msgpack_with_error_detail ---

class TestLoadMsgpackWithErrorDetail:
    """§3.5: the same decode, plus a located error."""

    ENTRY = LOAD_MSGPACK_DETAIL

    @pytest.mark.parametrize(
        'kind', payload_kinds('msgpack'), ids=[kind.key for kind in payload_kinds('msgpack')]
    )
    @pytest.mark.parametrize(
        'name,raw', PAYLOAD_CASES['msgpack'], ids=[name for name, _ in PAYLOAD_CASES['msgpack']]
    )
    def test_an_accepted_payload_matches_plain_bytes(self, kind, name, raw):
        expected = _answer(self.ENTRY, raw, Rep)
        assert expected[0] != 'raised', (name, expected)
        assert _answer(self.ENTRY, kind.make(raw), Rep) == expected, (kind.key, name)

    def test_a_nested_error_keeps_its_path(self):
        result, errors = _answered(self.ENTRY, MSGPACK_TYPE_ERROR, Rep)

        assert result is NODEFAULT
        assert errors[0].loc == ('a',)
        assert errors[0].loc_resolved is True
        assert errors[0].error_value == 'bad'
        assert errors[0].error_value_resolved is True

    def test_a_malformed_payload_confirms_nothing(self):
        result, errors = _answered(self.ENTRY, MSGPACK_MALFORMED, Rep)

        assert result is NODEFAULT
        assert errors[0].loc_resolved is False
        assert errors[0].error_value_resolved is False

    @pytest.mark.parametrize(
        'kind', _xfail(
            refused_kinds('msgpack'), 'a data type the decoder can not read must come back as a root error, not raise')
    )
    def test_an_unreadable_data_type_is_a_root_error(self, kind):
        _assert_unreadable_data(self.ENTRY, kind, Rep, NODEFAULT)

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(MSGPACK_OK, model)

    def test_a_decoder_of_the_other_format_raises(self):
        with pytest.raises(TypeError, match=r'load_msgpack_with_error_detail\(\).*msgpack'):
            self.ENTRY.fn(MSGPACK_OK, CROSS_FORMAT['msgpack'])


# --- 3.6 load_msgpack_with_default ---

class TestLoadMsgpackWithDefault:
    """§3.6: repair or fall back, so a caller always gets an answer."""

    ENTRY = LOAD_MSGPACK_DEFAULT

    @pytest.mark.parametrize(
        'kind', payload_kinds('msgpack'), ids=[kind.key for kind in payload_kinds('msgpack')]
    )
    @pytest.mark.parametrize(
        'name,raw', PAYLOAD_CASES['msgpack'], ids=[name for name, _ in PAYLOAD_CASES['msgpack']]
    )
    def test_an_accepted_payload_matches_plain_bytes(self, kind, name, raw):
        expected = _answer(self.ENTRY, raw, Rep)
        assert expected[0] != 'raised', (name, expected)
        assert _answer(self.ENTRY, kind.make(raw), Rep) == expected, (kind.key, name)

    def test_a_repairable_error_returns_a_result_and_the_errors(self):
        result, errors = _answered(self.ENTRY, MSGPACK_TYPE_ERROR, Rep)

        assert result == Rep()
        assert [error.loc for error in errors] == [('a',)]
        assert [error.type for error in errors] == [ErrorType.TYPE_MISMATCH]

    def test_a_required_field_model_answers_with_noddefault(self):
        result, errors = _answered(self.ENTRY, MSGPACK_MALFORMED, Req)

        assert result is NODEFAULT
        assert errors[0].type is ErrorType.MSGPACK_MALFORMED
        assert errors[0].loc_resolved is False

    @pytest.mark.parametrize(
        'kind', _xfail(
            refused_kinds('msgpack'), 'a data type the decoder can not read must fall back, not raise')
    )
    @pytest.mark.parametrize('model,expected', [(Rep, Rep()), (Req, NODEFAULT)], ids=['all-defaults', 'required'])
    def test_an_unreadable_data_type_is_a_root_error(self, kind, model, expected):
        _assert_unreadable_data(self.ENTRY, kind, model, expected)

    @pytest.mark.xfail(
        strict=True, reason='a str payload must fall back to the root default, not raise')
    def test_a_str_payload_falls_back(self):
        _assert_unreadable_data(self.ENTRY, BY_KIND['str'], Rep, Rep())

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn(MSGPACK_OK, model)

    def test_a_decoder_of_the_other_format_raises(self):
        with pytest.raises(TypeError, match=r'load_msgpack_with_default\(\).*msgpack'):
            self.ENTRY.fn(MSGPACK_OK, CROSS_FORMAT['msgpack'])


# --- 3.7 convert_with_error ---

class TestConvertWithError:
    """§3.7: an in-memory object, so every object is data and none is a payload."""

    ENTRY = CONVERT_ERROR

    @pytest.mark.parametrize('kind', _convert_params())
    def test_every_data_type_follows_msgspec(self, kind):
        _assert_follows_msgspec(self.ENTRY, kind, Rep, NODEFAULT)

    def test_a_valid_mapping_succeeds(self):
        result, error = self.ENTRY.fn({'a': 1}, Rep)

        assert result == Rep(a=1)
        assert error is NODEFAULT

    def test_a_payload_shaped_object_is_not_decoded(self):
        result, error = self.ENTRY.fn(JSON_OK, Rep)

        assert result is NODEFAULT
        assert error.type is ErrorType.TYPE_MISMATCH
        assert error.loc == ()

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn({'a': 1}, model)

    @pytest.mark.parametrize('label,kwargs', BAD_OPTIONS, ids=BAD_OPTION_IDS)
    def test_a_bad_option_raises(self, label, kwargs):
        with pytest.raises(TypeError):
            self.ENTRY.fn({'a': 1}, Rep, **kwargs)


# --- 3.8 convert_with_error_detail ---

class TestConvertWithErrorDetail:
    """§3.8: an in-memory object, plus the offending value."""

    ENTRY = CONVERT_DETAIL

    @pytest.mark.parametrize('kind', _convert_params())
    def test_every_data_type_follows_msgspec(self, kind):
        _assert_follows_msgspec(self.ENTRY, kind, Rep, NODEFAULT)

    def test_a_nested_error_names_its_location_and_value(self):
        result, errors = _answered(self.ENTRY, {'a': 'bad'}, Rep)

        assert result is NODEFAULT
        assert errors[0].loc == ('a',)
        assert errors[0].loc_resolved is True
        assert errors[0].error_value == 'bad'
        assert errors[0].error_value_resolved is True

    def test_a_root_mismatch_carries_the_whole_data(self):
        data = 42
        result, errors = _answered(self.ENTRY, data, Rep)

        assert result is NODEFAULT
        assert errors[0].loc == ()
        assert errors[0].loc_resolved is True
        assert errors[0].error_value is data
        assert errors[0].error_value_resolved is True

    def test_from_attributes_accepts_a_source_object(self):
        class Source:
            upper = 'u'
            amount = 1

        result, error = self.ENTRY.fn(Source(), Doc, from_attributes=True)

        assert result == Doc(upper='u', amount=1)
        assert error is NODEFAULT

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn({'a': 1}, model)

    @pytest.mark.parametrize('label,kwargs', BAD_OPTIONS, ids=BAD_OPTION_IDS)
    def test_a_bad_option_raises(self, label, kwargs):
        with pytest.raises(TypeError):
            self.ENTRY.fn({'a': 1}, Rep, **kwargs)


# --- 3.9 convert_with_default ---

class TestConvertWithDefault:
    """§3.9: repair an in-memory object, or fall back to the root default."""

    ENTRY = CONVERT_DEFAULT

    @pytest.mark.parametrize('kind', _convert_params())
    @pytest.mark.parametrize('model,expected', [(Rep, Rep()), (Req, NODEFAULT)], ids=['all-defaults', 'required'])
    def test_every_data_type_follows_msgspec(self, kind, model, expected):
        _assert_follows_msgspec(self.ENTRY, kind, model, expected)

    def test_a_repairable_error_returns_a_result_and_the_errors(self):
        result, errors = _answered(self.ENTRY, {'a': 'bad'}, Rep, guess_default=True)

        assert result == Rep()
        assert [error.loc for error in errors] == [('a',)]

    def test_a_required_field_model_can_not_fall_back(self):
        result, errors = _answered(self.ENTRY, {'a': 'bad'}, Req)

        assert result is NODEFAULT
        assert errors[0].loc == ('a',)
        assert errors[0].loc_resolved is False

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    def test_a_bad_model_raises(self, label, model):
        with pytest.raises(TypeError, match='is not supported'):
            self.ENTRY.fn({'a': 1}, model)

    @pytest.mark.parametrize('label,kwargs', BAD_OPTIONS, ids=BAD_OPTION_IDS)
    def test_a_bad_option_raises(self, label, kwargs):
        with pytest.raises(TypeError):
            self.ENTRY.fn({'a': 1}, Rep, **kwargs)


# --- 3.10 resolve_error ---

INPUT_REJECTED_MESSAGES = [
    msgspecerror.const.MSG_RAW_FROM_MEMORY,
    msgspecerror.const.MSG_RAW_FROM_DECODED,
    msgspecerror.const.MSG_LOCATION_CONFLICT,
    msgspecerror.const.MSG_REPAIR_STALLED,
    msgspecerror.const.MSG_REPAIR_EXHAUSTED,
    msgspecerror.const.MSG_STRUCT_DEFAULTS,
    msgspecerror.const.MSG_UNICODE_ENCODE_FAILED,
    msgspecerror.const.MSG_UNICODE_DECODE_FAILED,
]


class TestResolveError:
    """§3.10: a walk over the data, never a decode."""

    @pytest.mark.parametrize('kind', INPUT_KINDS, ids=KIND_IDS)
    def test_a_root_error_holds_the_whole_document(self, kind):
        data = kind.make(JSON_OK)
        error = parse_msgspec_error('Expected `int`, got `str`')

        detail = resolve_error(error, data, Rep)

        assert detail.loc == ()
        assert detail.loc_resolved is True
        assert detail.error_value is data
        assert detail.error_value_resolved is True

    @pytest.mark.parametrize('kind', [kind for kind in INPUT_KINDS if kind.key != 'dict'], ids=[
        kind.key for kind in INPUT_KINDS if kind.key != 'dict'
    ])
    def test_a_nested_error_is_not_confirmed_on_unreadable_data(self, kind):
        data = kind.make(JSON_OK)
        error = parse_msgspec_error('Expected `int`, got `str` - at `$.a`')

        detail = resolve_error(error, data, Rep)

        assert detail.loc == ('a',)
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False

    def test_a_nested_error_is_confirmed_on_matching_data(self):
        detail = resolve_error(parse_msgspec_error('Expected `int`, got `str` - at `$.a`'), {'a': 'bad'}, Rep)

        assert detail.loc == ('a',)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'
        assert detail.error_value_resolved is True

    @pytest.mark.parametrize(
        'kind',
        _xfail(
            [kind for kind in INPUT_KINDS if not _reads_as_an_object(kind.make(JSON_OK))],
            'a missing field is not confirmed on data the model can not read as an object')
    )
    def test_from_attributes_does_not_confirm_an_unreadable_object(self, kind):
        data = kind.make(JSON_OK)
        error = parse_msgspec_error('Object missing required field `upper` - at `$`')

        detail = resolve_error(error, data, Doc, from_attributes=True)

        assert detail.loc == ('upper',)
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False

    @pytest.mark.parametrize(
        'kind', [kind for kind in INPUT_KINDS if _reads_as_an_object(kind.make(JSON_OK))], ids=[
            kind.key for kind in INPUT_KINDS if _reads_as_an_object(kind.make(JSON_OK))
        ]
    )
    def test_from_attributes_confirms_a_value_it_can_read(self, kind):
        """The control: an object msgspec reads may be missing the field."""
        data = kind.make(JSON_OK)
        error = parse_msgspec_error('Object missing required field `upper` - at `$`')

        detail = resolve_error(error, data, Doc, from_attributes=True)

        assert detail.loc == ('upper',)
        assert detail.loc_resolved is True

    @pytest.mark.parametrize('message', INPUT_REJECTED_MESSAGES, ids=[
        message.split(': ')[-1][:40].replace(' ', '-') for message in INPUT_REJECTED_MESSAGES
    ])
    @pytest.mark.xfail(strict=True, reason='a verdict about the call locates nothing, it is not a root error')
    def test_an_input_rejected_verdict_is_not_confirmed(self, message):
        verdict = ErrorInfo(msg=message, type=ErrorType.INPUT_REJECTED, loc=())

        detail = resolve_error(verdict, {'a': 1}, Rep)

        assert detail.loc == ()
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False

    @pytest.mark.parametrize('label,model', BAD_MODELS, ids=BAD_MODEL_IDS)
    @pytest.mark.xfail(strict=True, reason='a model the caller got wrong must raise, not answer with a flag')
    def test_a_bad_model_raises(self, label, model):
        error = parse_msgspec_error('Expected `int`, got `str` - at `$.a`')

        with pytest.raises(TypeError, match='is not supported'):
            resolve_error(error, {'a': 'x'}, model)

    @pytest.mark.parametrize('loc', ['a', 1, None, {'a': 1}, ['a', object()]], ids=[
        'str', 'int', 'none', 'dict', 'list-with-object'
    ])
    def test_a_location_that_is_not_a_path_confirms_nothing(self, loc):
        error = ErrorInfo(msg='Expected `int`, got `str`', type=ErrorType.TYPE_MISMATCH, loc=loc)

        detail = resolve_error(error, {'a': 1}, Rep)

        assert detail.loc == ()
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False


# --- Support: the catalogs the matrix is built on ---

class TestThePayloadCatalogMatchesMsgspec:
    """The table says what msgspec does, so the matrix can not drift from it."""

    @pytest.mark.parametrize('kind', INPUT_KINDS, ids=KIND_IDS)
    def test_json_verdict(self, kind):
        self._check(kind, msgspec.json.decode, JSON_OK, kind.json_verdict)

    @pytest.mark.parametrize('kind', INPUT_KINDS, ids=KIND_IDS)
    def test_msgpack_verdict(self, kind):
        self._check(kind, msgspec.msgpack.decode, MSGPACK_OK, kind.msgpack_verdict)

    @staticmethod
    def _check(kind, decode, raw, expected):
        value = kind.make(raw)
        try:
            decode(value)
        except msgspec.DecodeError:
            # A payload msgspec reads but can not parse: accepted, the content
            # is simply not a document of this codec
            assert expected is None, f'{kind.key}: msgspec read it as a payload but it was declared refused'
        except (TypeError, BufferError) as e:
            assert expected is type(e), f'{kind.key}: expected {expected}, got {type(e).__name__}: {e}'
        except ValueError as e:
            # A released view raises a plain ValueError, not a DecodeError
            assert expected is type(e), f'{kind.key}: expected {expected}, got {type(e).__name__}: {e}'
        else:
            assert expected is None, f'{kind.key}: expected {expected}, msgspec accepted the payload'

    def test_memoryview_can_not_be_subclassed(self):
        """There is no memoryview row because the type can not be inherited."""
        with pytest.raises(TypeError):
            type('MemoryViewSub', (memoryview,), {})


class TestTheModelCatalogMatchesMsgspec:
    """
    The discriminator behind "a model error is not a data error".

    The three ways msgspec can judge a model - building a json decoder, building
    a msgpack decoder, and converting with a harmless value - have to agree, or
    one entry would call a caller bug a data error while another would not.
    """

    SUPPORTED = [
        ('struct', Rep),
        ('struct-with-raw', RawReq),
        ('struct-array-like', ArrRep),
        ('dataclass', DcRep),
        ('typed-dict', TdRep),
        ('named-tuple', NamedRep),
        ('enum', Colour),
        ('annotated', Annotated[int, Meta(ge=1)]),
        ('decimal', decimal.Decimal),
        ('literal', Literal['a', 'b']),
        ('dict-bytes-key', dict[bytes, int]),
        ('dict-tuple-key', dict[tuple[int, int], str]),
        ('list-of-raw', list[Raw]),
        ('set', set[int]),
        ('frozenset', frozenset[int]),
        ('bare-tuple', tuple),
        ('bare-dict', dict),
        ('bare-list', list),
        ('union', int | str),
        ('optional', int | None),
        ('bytes', bytes),
        ('bytearray', bytearray),
        ('memoryview', memoryview),
        ('datetime', datetime.datetime),
        ('uuid', uuid.UUID),
        ('any', Any),
        ('raw', Raw),
    ]

    UNSUPPORTED = BAD_MODELS + [('plain-instance', DcRep(1))]

    CATALOG = (
        [(name, model, True) for name, model in SUPPORTED]
        + [(name, model, False) for name, model in UNSUPPORTED]
    )
    CATALOG_IDS = [name for name, _, _ in CATALOG]

    @pytest.mark.parametrize('name,model,supported', CATALOG, ids=CATALOG_IDS)
    def test_json_decoder_agrees(self, name, model, supported):
        self._check(name, lambda: msgspec.json.Decoder(model), supported)

    @pytest.mark.parametrize('name,model,supported', CATALOG, ids=CATALOG_IDS)
    def test_msgpack_decoder_agrees(self, name, model, supported):
        self._check(name, lambda: msgspec.msgpack.Decoder(model), supported)

    @pytest.mark.parametrize('name,model,supported', CATALOG, ids=CATALOG_IDS)
    def test_convert_agrees(self, name, model, supported):
        self._check(name, lambda: msgspec.convert(None, type=model), supported)

    @staticmethod
    def _check(name, probe, supported):
        try:
            probe()
        except TypeError:
            assert supported is False, f'{name}: refused, but the catalog calls it supported'
        except msgspec.ValidationError:
            assert supported is True, f'{name}: refused the data, the model itself is supported'
        else:
            assert supported is True, f'{name}: accepted, but the catalog calls it unsupported'


class TestTheMatrixIsComplete:
    """Guards that keep the matrix from losing a row while it is edited."""

    def test_every_public_entry_has_one_class(self):
        classes = [
            TestLoadJsonWithError,
            TestLoadJsonWithErrorDetail,
            TestLoadJsonWithDefault,
            TestLoadMsgpackWithError,
            TestLoadMsgpackWithErrorDetail,
            TestLoadMsgpackWithDefault,
            TestConvertWithError,
            TestConvertWithErrorDetail,
            TestConvertWithDefault,
            TestResolveError,
        ]
        entries = {entry.name for entry in ENTRIES}

        assert len(classes) == 10
        for cls in classes:
            if cls is TestResolveError:
                assert 'ENTRY' not in vars(cls)
            else:
                assert cls.ENTRY.name in entries, cls.__name__

    def test_every_input_kind_has_a_unique_key(self):
        assert len(KIND_IDS) == len(set(KIND_IDS))

    def test_every_public_entry_is_covered(self):
        assert {entry.name for entry in ENTRIES} == {
            'load_json_with_error',
            'load_json_with_error_detail',
            'load_json_with_default',
            'load_msgpack_with_error',
            'load_msgpack_with_error_detail',
            'load_msgpack_with_default',
            'convert_with_error',
            'convert_with_error_detail',
            'convert_with_default',
        }
