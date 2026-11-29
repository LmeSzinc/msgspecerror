"""Field names that spell the literals a msgspec message is built from.

A message is `<body> - at `<path>`, and the parser finds the separator with a
`partition`, so the first occurrence wins. Whether a name that spells a literal
hurts depends on where the name stands:

- In the path (after the separator) the real separator is the first one, so a
  name holding `` - at `$ `` or `` - at `key` in `$ `` stays in one piece. Such
  a name parses, resolves and repairs today, and the tests below say so.
- In the body (the name of a missing or an unknown field) the name sits before
  the separator, so the keyword inside it is the one the split finds: the name
  is cut and the tail is read as a path. Those cases are `xfail`: the tests
  assert the location a caller deserves, so the day the parser reads the body
  name the same tests start to pass.
- A name holding `.` or `[` is cut by the path split itself, whatever it stands
  for; that family is also `xfail` here and is tracked with the path metachars.

Each case decodes, parses and repairs once: no test relies on a cached reading,
and no test depends on the order the names are listed in.
"""
from typing import Dict, List

import msgspec
import pytest
from msgspec import NODEFAULT, field
from msgspec.msgpack import encode as msgpack_encode

from msgspecerror import (
    load_json_with_default, load_json_with_error_detail, load_msgpack_with_default, parse_msgspec_error
)
from msgspecerror.const import ErrorType
# The literals the parser itself splits a message on
from msgspecerror.parse_path import KEY_at, KEY_at_key_in

# Names a path reads in one piece: no `.` and no `[`, so the only split they can
# meet is the message separator, and that one is written before them.
SEPARATOR_NAMES = [
    KEY_at,
    'a' + KEY_at + 'b',
    KEY_at_key_in,
    'a' + KEY_at_key_in + '`',
]

# The same literals next to a `.`, which the path split cuts on its own.
SEPARATOR_AND_SYNTAX = [
    'x' + KEY_at + '.ghost`',
    'a' + KEY_at_key_in + '.b',
]

# Names that equal the placeholder text, or spell path syntax.
PLACEHOLDER_NAMES = ['...', '...key']
SYNTAX_NAMES = ['[...]', '[0]', 'item.name', 'item[0]', 'user[0]name']
DOT_NAMES = ['.', '..x', '...x']

# Punctuation the path text does not use, so the plain split is already right.
PLAIN_PUNCTUATION = ['', 'a`b', '`tick', 'tick`', '$', 'a$b', 'a]b', '[x]', 'user[]', 'user[[']

# Every name above, for the cases that hold for all of them
ALL_NAMES = SEPARATOR_NAMES + SEPARATOR_AND_SYNTAX + PLACEHOLDER_NAMES + SYNTAX_NAMES \
    + DOT_NAMES + PLAIN_PUNCTUATION

# A name that stands in the message body is read as a whole: the split looks for
# the separator literal, which a name only holds when it spells that literal.
BODY_SAFE = ['plain', 'a.b', KEY_at_key_in]
BODY_CUT = [KEY_at, 'a' + KEY_at + 'b']


def _row(name):
    """A struct whose int field encodes as `name`, plus a sibling to keep."""
    return msgspec.defstruct('Row', [
        ('x', int, field(name=name, default=7)),
        ('keep', str, 'default'),
    ])


def _needs(name):
    """A struct whose only field is required, so a missing one can not be fixed."""
    return msgspec.defstruct('Needs', [('x', int, field(name=name))])


def _strict():
    """A struct that rejects unknown keys and holds one typed field."""
    return msgspec.defstruct('Strict', [('keep', str, 'default')], forbid_unknown_fields=True)


def _message(payload, model):
    """Return the message msgspec raises for `payload`."""
    try:
        msgspec.json.decode(payload, type=model)
    except msgspec.ValidationError as exc:
        return str(exc)
    raise AssertionError(f'{payload!r} did not fail {model}')


def _bad_value_text(name):
    """The message of a bad value under `name`, written without a decode."""
    return f'Expected `int`, got `str` - at `$.{name}`'


def _missing_text(name):
    """The message of a missing field named `name`, written without a decode."""
    return f'Object missing required field `{name}`'


def _unknown_text(name):
    """The message of an unknown key named `name`, written without a decode."""
    return f'Object contains unknown field `{name}`'


def _check_a_bad_value(model, name):
    """Check the parse, the detail walk and the repair of a bad value under `name`."""
    payload = msgspec.json.encode({name: 'bad', 'keep': 'important'})

    error = parse_msgspec_error(_message(payload, model))
    assert error.type is ErrorType.TYPE_MISMATCH
    assert error.loc == (name,)

    detail = load_json_with_error_detail(payload, model)[1]
    assert detail.loc == (name,)
    assert detail.loc_resolved is True
    assert detail.error_value_resolved is True
    assert detail.error_value == 'bad'

    result, errors = load_json_with_default(payload, model)
    assert result == model(x=7, keep='important')
    assert [e.loc for e in errors] == [(name,)]


class TestNameThatSpellsTheSeparator:
    """A name holding a message literal, standing in the path, is one name."""

    @pytest.mark.parametrize('name', SEPARATOR_NAMES)
    def test_the_name_is_the_location(self, name):
        _check_a_bad_value(_row(name), name)

    @pytest.mark.parametrize('name', SEPARATOR_NAMES)
    def test_the_name_survives_one_level_down(self, name):
        inner = _row(name)
        outer = msgspec.defstruct('Outer', [('inner', inner, field(default_factory=inner))])
        payload = msgspec.json.encode({'inner': {name: 'bad', 'keep': 'important'}})

        detail = load_json_with_error_detail(payload, outer)[1]
        assert detail.loc == ('inner', name)
        assert detail.loc_resolved is True

        result, errors = load_json_with_default(payload, outer)
        assert result == outer(inner=inner(x=7, keep='important'))
        assert [e.loc for e in errors] == [('inner', name)]

    @pytest.mark.parametrize('name', SEPARATOR_NAMES)
    def test_the_name_survives_a_dict_entry(self, name):
        model = _row(name)
        payload = msgspec.json.encode({'k': {name: 'bad'}})

        detail = load_json_with_error_detail(payload, Dict[str, model])[1]
        assert detail.loc == ('k', name)
        assert detail.loc_resolved is True

        result, errors = load_json_with_default(payload, Dict[str, model])
        assert result == {'k': model(x=7)}
        assert [e.loc for e in errors] == [('k', name)]

    @pytest.mark.parametrize('name', SEPARATOR_NAMES)
    def test_the_name_survives_a_list_item(self, name):
        model = _row(name)
        payload = msgspec.json.encode([{name: 'bad'}])

        result, errors = load_json_with_default(payload, List[model])
        assert result == [model(x=7)]
        assert [e.loc for e in errors] == [(0, name)]

    @pytest.mark.parametrize('name', SEPARATOR_NAMES)
    def test_the_name_survives_msgpack(self, name):
        """msgpack writes the same path text, so the same rules apply."""
        model = _row(name)
        payload = msgpack_encode({name: 'bad', 'keep': 'important'})

        result, errors = load_msgpack_with_default(payload, model)
        assert result == model(x=7, keep='important')
        assert [e.loc for e in errors] == [(name,)]


class TestSeparatorNameThatAlsoHoldsSyntax:
    """A keyword name is only cut by the `.` it also holds."""

    @pytest.mark.parametrize('name', SEPARATOR_AND_SYNTAX)
    @pytest.mark.xfail(strict=True, reason='the path split cuts the name on its `.`')
    def test_the_name_is_one_segment(self, name):
        _check_a_bad_value(_row(name), name)


class TestPlaceholderTextAsAName:
    """A real name equal to the placeholder text is still a concrete name."""

    @pytest.mark.parametrize('name', PLACEHOLDER_NAMES)
    @pytest.mark.xfail(strict=True, reason='a name equal to `...` is read as a dict placeholder')
    def test_the_name_is_not_a_placeholder(self, name):
        _check_a_bad_value(_row(name), name)


class TestPathSyntaxAsAName:
    """A name holding `.` or `[...]` is cut by the path split itself."""

    @pytest.mark.parametrize('name', SYNTAX_NAMES)
    @pytest.mark.xfail(strict=True, reason='the path split reads the name as structure')
    def test_the_name_is_one_segment(self, name):
        _check_a_bad_value(_row(name), name)


class TestDotOnlyName:
    """A name made of dots is a run of empty segments once split."""

    @pytest.mark.parametrize('name', DOT_NAMES)
    @pytest.mark.xfail(strict=True, reason='every dot of the name becomes a separator')
    def test_the_name_is_one_segment(self, name):
        _check_a_bad_value(_row(name), name)


class TestPunctuationThatIsNotPathSyntax:
    """Punctuation the path text does not use needs no repair of its own."""

    @pytest.mark.parametrize('name', PLAIN_PUNCTUATION)
    def test_the_name_is_the_location(self, name):
        _check_a_bad_value(_row(name), name)


class TestMissingFieldNamedLikeALiteral:
    """A missing field is reported by its name, which sits in the message body."""

    @pytest.mark.parametrize('name', BODY_SAFE)
    def test_the_name_is_the_location(self, name):
        model = _needs(name)
        detail = load_json_with_error_detail(b'{}', model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == (name,)
        assert detail.loc_resolved is True

        result, errors = load_json_with_default(b'{}', model)
        assert result is NODEFAULT
        assert errors[0].loc == (name,)

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the keyword inside the name moves the split out of it')
    def test_a_keyword_name_is_the_location(self, name):
        model = _needs(name)
        detail = load_json_with_error_detail(b'{}', model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == (name,)


class TestUnknownFieldNamedLikeALiteral:
    """An unknown key is reported by its name, and the repair deletes that key."""

    @pytest.mark.parametrize('name', BODY_SAFE)
    def test_the_unknown_key_is_deleted(self, name):
        model = _strict()
        payload = msgspec.json.encode({'keep': 'from-input', name: 1})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == (name,)
        assert detail.loc_resolved is True

        result, errors = load_json_with_default(payload, model)
        assert result == model(keep='from-input')
        assert [e.loc for e in errors] == [(name,)]

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the split names a key that does not exist, so the row is reset')
    def test_a_keyword_name_is_the_deleted_key(self, name):
        """The location must name the key, and the sibling value must survive."""
        model = _strict()
        payload = msgspec.json.encode({'keep': 'from-input', name: 1})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.loc == (name,)

        result, errors = load_json_with_default(payload, model)
        assert result == model(keep='from-input')
        assert [e.loc for e in errors] == [(name,)]


class TestTheMessageTextAlone:
    """
    The same names read from a message written by hand.

    Every case above reaches the parser through a decode, so a failure could in
    principle come from msgspec rather than from the parse. The tests here write
    the message down and hand it to the parser directly, which is the same input
    minus the decoder. The written text is checked against the raised one first,
    so these tests read exactly what msgspec reads.
    """

    @pytest.mark.parametrize('name', ALL_NAMES)
    def test_the_written_message_is_the_raised_one(self, name):
        """A written message is the one msgspec produces, character for character."""
        model = _row(name)
        payload = msgspec.json.encode({name: 'bad', 'keep': 'important'})
        assert _bad_value_text(name) == _message(payload, model)

    @pytest.mark.parametrize('name', SEPARATOR_NAMES + PLAIN_PUNCTUATION)
    def test_a_plain_name_is_one_segment(self, name):
        error = parse_msgspec_error(_bad_value_text(name))
        assert error.type is ErrorType.TYPE_MISMATCH
        assert error.loc == (name,)

    @pytest.mark.parametrize('name', SEPARATOR_AND_SYNTAX)
    @pytest.mark.xfail(strict=True, reason='the path split cuts the name on its `.`')
    def test_a_keyword_name_next_to_a_dot_is_one_segment(self, name):
        assert parse_msgspec_error(_bad_value_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', PLACEHOLDER_NAMES)
    @pytest.mark.xfail(strict=True, reason='a name equal to `...` is read as a dict placeholder')
    def test_a_placeholder_text_name_is_one_segment(self, name):
        assert parse_msgspec_error(_bad_value_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', SYNTAX_NAMES)
    @pytest.mark.xfail(strict=True, reason='the path split reads the name as structure')
    def test_a_syntax_name_is_one_segment(self, name):
        assert parse_msgspec_error(_bad_value_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', DOT_NAMES)
    @pytest.mark.xfail(strict=True, reason='every dot of the name becomes a separator')
    def test_a_dot_name_is_one_segment(self, name):
        assert parse_msgspec_error(_bad_value_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', BODY_SAFE)
    def test_a_body_name_is_one_segment(self, name):
        """The body reads the name as a whole, whatever it spells."""
        missing = parse_msgspec_error(_missing_text(name))
        assert missing.type is ErrorType.MISSING_FIELD
        assert missing.loc == (name,)

        unknown = parse_msgspec_error(_unknown_text(name))
        assert unknown.type is ErrorType.UNKNOWN_FIELD
        assert unknown.loc == (name,)

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the keyword inside the name moves the split out of it')
    def test_a_body_name_holding_the_keyword_is_one_segment(self, name):
        assert parse_msgspec_error(_missing_text(name)).loc == (name,)
        assert parse_msgspec_error(_unknown_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', BODY_SAFE + BODY_CUT)
    def test_the_text_and_the_decode_reach_the_same_location(self, name):
        """The two halves of every body case agree; only the expectation differs."""
        model = _needs(name)
        assert parse_msgspec_error(_missing_text(name)).loc \
            == parse_msgspec_error(_message(b'{}', model)).loc

        strict = _strict()
        payload = msgspec.json.encode({'keep': 'v', name: 1})
        assert parse_msgspec_error(_unknown_text(name)).loc \
            == parse_msgspec_error(_message(payload, strict)).loc
