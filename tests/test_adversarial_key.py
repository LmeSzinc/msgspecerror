"""Field names that spell the literals a msgspec message is built from.

A message is `<body> - at `<path>`, and the parser finds the separator with a
`partition`, so the first occurrence wins. Whether a name that spells a literal
hurts depends on where the name stands:

- In the path (after the separator) the real separator is the first one, so a
  name holding `` - at `$ `` or `` - at `key` in `$ `` stays in one piece. Such
  a name parses, resolves and repairs today, and the tests below say so.
- In the body (the name of a missing or an unknown field) msgspec wraps the
  name in backticks, and the wrapping delimits it: the closing backtick ends the
  message or opens the path. A name holding that backtick right before the plain
  separator leaves a shorter reading as well, which only a model can settle;
  those cases are `xfail`, and they assert the location a caller deserves, so
  the day the model settles it the same tests start to pass. A name holding it
  before the key separator is not ambiguous: a name is reported at a plain path
  only, so that backtick can not be the wrapper's.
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

# Names made of the backtick itself, which is also the wrapper of a body name.
BACKTICK_NAMES = ['``', 'a``b', '```']

# A backtick right before the plain separator: the name ends where the reader
# looks for the wrapping, so the text alone can not tell the name from a shorter
# name followed by a path.
BACKTICK_AT = ['`' + KEY_at, 'a`' + KEY_at + 'b']

# The same before the key separator, which never closes a wrapped name: a name is
# reported at a plain path only, so a cut there is inside the name.
BACKTICK_KEY_IN = ['`' + KEY_at_key_in, 'a`' + KEY_at_key_in + 'b']

# Every name holding a backtick right before a separator
BACKTICK_AND_SEPARATOR = BACKTICK_AT + BACKTICK_KEY_IN

# Every name above, for the cases that hold for all of them
ALL_NAMES = SEPARATOR_NAMES + SEPARATOR_AND_SYNTAX + PLACEHOLDER_NAMES + SYNTAX_NAMES \
    + DOT_NAMES + PLAIN_PUNCTUATION + BACKTICK_NAMES + BACKTICK_AND_SEPARATOR

# A name that stands in the message body is read from its backtick wrapping:
# the closing backtick ends the message or opens the path.
BODY_SAFE = ['plain', 'a.b', KEY_at, 'a' + KEY_at + 'b', KEY_at_key_in] + BACKTICK_KEY_IN
# A name holding a backtick right before the plain separator: that backtick also
# ends the message or opens a path, so the text reads it shorter.
BODY_CUT = BACKTICK_AT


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


MISSING_PREFIX = 'Object missing required field '
UNKNOWN_PREFIX = 'Object contains unknown field '
BODY_SEPARATORS = (KEY_at, KEY_at_key_in)


def _body_name(message, prefix):
    """
    Read a body name from the backticks that wrap it.

    The name follows an opening backtick right after the prefix, and it ends at
    the first backtick that ends the message or opens a path. That backtick is
    the one the wrapping puts there, so the text before it is the name whatever
    the name itself spells.

    Args:
        message (str): The message
        prefix (str): The text before the opening backtick

    Returns:
        str: The name between the wrapping backticks
    """
    return _body_names(message, prefix)[0]


def _body_names(message, prefix):
    """
    Every name the backticks of a body-name message let a reader see.

    A backtick ends the name when it ends the message or opens a path. A nested
    message holds two such backticks, and a name holding a backtick right before
    a separator holds more, so the text offers a short list instead of one name.

    Args:
        message (str): The message
        prefix (str): The text before the opening backtick

    Returns:
        list[str]: The names, the one the wrapper closes first at the front
    """
    body = message[len(prefix):]
    assert body.startswith('`'), message
    names = [
        body[1:pos]
        for pos, char in enumerate(body[1:], start=1)
        if char == '`' and (pos + 1 == len(body) or body.startswith(BODY_SEPARATORS, pos + 1))
    ]
    assert names, f'{message!r} has no closing backtick'
    return names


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
    @pytest.mark.xfail(strict=True, reason='the name holds the closing backtick, so the text reads it shorter')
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
    @pytest.mark.xfail(strict=True, reason='the name is read shorter, so the row is reset')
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
    @pytest.mark.xfail(strict=True, reason='the name holds the closing backtick, so the text reads it shorter')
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


class TestTheBodyNameWrapping:
    """
    A name in the message body is written between backticks, so it is recoverable.

    The separator alone can not delimit the name: a name may spell it. The
    wrapping can, because msgspec writes one backtick before the name and one
    after it, whatever the name holds. These tests pin that shape against the
    messages msgspec raises, since a reader that recovers the name relies on it.

    A nested message writes a path after the name, so its text also reads as one
    longer name that swallows the path. The text alone can not rule that out;
    the two readings are spelled by two different models, and only the model
    tells them apart.
    """

    @pytest.mark.parametrize('name', ALL_NAMES)
    def test_a_top_level_missing_name(self, name):
        message = _message(b'{}', _needs(name))
        assert message == MISSING_PREFIX + '`' + name + '`'
        assert _body_names(message, MISSING_PREFIX)[-1] == name

    @pytest.mark.parametrize('name', ALL_NAMES)
    def test_a_top_level_unknown_name(self, name):
        message = _message(msgspec.json.encode({'keep': 'v', name: 1}), _strict())
        assert message == UNKNOWN_PREFIX + '`' + name + '`'
        assert _body_names(message, UNKNOWN_PREFIX)[-1] == name

    @pytest.mark.parametrize('name', ALL_NAMES)
    def test_a_nested_missing_name(self, name):
        model = msgspec.defstruct('Outer', [('inner', _needs(name)), ('pad', int, 0)])
        message = _message(msgspec.json.encode({'inner': {}, 'pad': 0}), model)
        assert message.startswith(MISSING_PREFIX + '`' + name + '`')
        assert name in _body_names(message, MISSING_PREFIX)

    @pytest.mark.parametrize('name', ALL_NAMES)
    def test_a_nested_unknown_name(self, name):
        model = msgspec.defstruct('Outer', [('inner', _strict()), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {'keep': 'v', name: 1}, 'pad': 0})
        message = _message(payload, model)
        assert message.startswith(UNKNOWN_PREFIX + '`' + name + '`')
        assert name in _body_names(message, UNKNOWN_PREFIX)

    @pytest.mark.parametrize('name', [n for n in ALL_NAMES if n not in BACKTICK_AND_SEPARATOR])
    def test_the_first_name_is_the_name(self, name):
        """Without a backtick before a separator, the wrapper closes the name first."""
        assert _body_name(_message(b'{}', _needs(name)), MISSING_PREFIX) == name


class TestANameHoldingTheKeySeparator:
    """
    A name that holds a backtick right before the key separator.

    This family looks like the one above and is not: the key separator belongs
    to an error about a dict key, which carries no name, so it can never close a
    wrapped name. A name reported at a plain path that holds `` ` - at `key` in
    `$ `` therefore reads in one piece, in every context, and repairs as usual.
    """

    @pytest.mark.parametrize('name', BACKTICK_KEY_IN)
    def test_a_missing_field_is_the_path_and_the_name(self, name):
        model = msgspec.defstruct('Outer', [('inner', _needs(name)), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {}, 'pad': 0})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == ('inner', name)

        _, errors = load_json_with_default(payload, model)
        assert [error.loc for error in errors] == [('inner', name)]

    @pytest.mark.parametrize('name', BACKTICK_KEY_IN)
    def test_an_unknown_field_keeps_the_sibling(self, name):
        inner = _strict()
        model = msgspec.defstruct('Outer', [('inner', inner), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {'keep': 'from-input', name: 1}, 'pad': 7})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == ('inner', name)

        result, errors = load_json_with_default(payload, model)
        assert result == model(inner=inner(keep='from-input'), pad=7)
        assert [error.loc for error in errors] == [('inner', name)]

    @pytest.mark.parametrize('name', BACKTICK_KEY_IN)
    def test_the_name_is_the_location(self, name):
        _check_a_bad_value(_row(name), name)


class TestTheBodyNameInANestedMessage:
    """
    A nested message reports the path and the name, and both are read.

    The same text can also be produced by one name that holds the whole path,
    which is the ambiguity this family's reader has to live with: the text alone
    can not tell the two models apart.
    """

    @pytest.mark.parametrize('name', BODY_SAFE)
    def test_a_missing_field_is_the_path_and_the_name(self, name):
        model = msgspec.defstruct('Outer', [('inner', _needs(name)), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {}, 'pad': 0})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == ('inner', name)

    @pytest.mark.parametrize('name', BODY_SAFE)
    def test_an_unknown_field_keeps_the_sibling(self, name):
        inner = _strict()
        model = msgspec.defstruct('Outer', [('inner', inner), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {'keep': 'from-input', name: 1}, 'pad': 7})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == ('inner', name)

        result, errors = load_json_with_default(payload, model)
        assert result == model(inner=inner(keep='from-input'), pad=7)
        assert [error.loc for error in errors] == [('inner', name)]

    def test_a_top_level_name_can_spell_a_nested_message(self):
        """One text, two models: a nested `plain`, or one name holding the path."""
        model = msgspec.defstruct('Outer', [('inner', _needs('plain')), ('pad', int, 0)])
        nested = _message(msgspec.json.encode({'inner': {}, 'pad': 0}), model)

        spelled = 'plain`' + KEY_at + '.inner'
        assert _message(b'{}', _needs(spelled)) == nested
        assert _body_names(nested, MISSING_PREFIX) == ['plain', spelled]


class TestANameHoldingTheClosingBacktick:
    """
    A name that holds a backtick right before the plain separator.

    The wrapper is the only thing that delimits a body name, so the reader looks
    for the first backtick that ends the message or opens a path. A name holding
    that backtick itself offers such an end of its own, and the text can not say
    which one is the wrapper's: `` a` - at `$b `` is one name, and it is also a
    field `a` missing at `$.b`. Both are messages a real model can produce, so
    the text alone is not enough for this family.

    The message is what it is, so the tests below first pin the text, then the
    location a caller deserves. The location is `xfail`: today the reader stops
    at the backtick inside the name and reports a shorter name at a made-up
    path, and the detail even calls that location resolved.
    """

    @pytest.mark.parametrize('name', BODY_CUT)
    def test_the_missing_message_is_the_wrapped_name(self, name):
        assert _message(b'{}', _needs(name)) == MISSING_PREFIX + '`' + name + '`'

    @pytest.mark.parametrize('name', BODY_CUT)
    def test_the_unknown_message_is_the_wrapped_name(self, name):
        message = _message(msgspec.json.encode({'keep': 'v', name: 1}), _strict())
        assert message == UNKNOWN_PREFIX + '`' + name + '`'

    @pytest.mark.parametrize('name', BODY_CUT)
    def test_the_nested_message_holds_the_name_and_the_path(self, name):
        model = msgspec.defstruct('Outer', [('inner', _needs(name)), ('pad', int, 0)])
        message = _message(msgspec.json.encode({'inner': {}, 'pad': 0}), model)
        assert message == MISSING_PREFIX + '`' + name + '`' + KEY_at + '.inner`'

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the backtick inside the name is read as its end')
    def test_the_missing_location_is_the_name(self, name):
        assert parse_msgspec_error(_missing_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the backtick inside the name is read as its end')
    def test_the_unknown_location_is_the_name(self, name):
        assert parse_msgspec_error(_unknown_text(name)).loc == (name,)

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the backtick inside the name is read as its end')
    def test_the_nested_missing_location_is_the_path_and_the_name(self, name):
        model = msgspec.defstruct('Outer', [('inner', _needs(name)), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {}, 'pad': 0})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == ('inner', name)

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the backtick inside the name is read as its end')
    def test_the_nested_unknown_location_is_the_path_and_the_name(self, name):
        model = msgspec.defstruct('Outer', [('inner', _strict()), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {'keep': 'v', name: 1}, 'pad': 0})

        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == ('inner', name)

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='a wrong location is reported as resolved')
    def test_the_detail_does_not_resolve_a_wrong_location(self, name):
        """A resolved detail claims the walk reached one concrete entry."""
        detail = load_json_with_error_detail(b'{}', _needs(name))[1]
        assert detail.loc == (name,)
        assert detail.loc_resolved is True

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the walk follows the shorter name, so the row is reset')
    def test_the_unknown_key_repair_keeps_the_sibling(self, name):
        inner = _strict()
        model = msgspec.defstruct('Outer', [('inner', inner), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {'keep': 'from-input', name: 1}, 'pad': 7})

        result, errors = load_json_with_default(payload, model)
        assert result == model(inner=inner(keep='from-input'), pad=7)
        assert [error.loc for error in errors] == [('inner', name)]

    @pytest.mark.parametrize('name', BODY_CUT)
    @pytest.mark.xfail(strict=True, reason='the walk follows the shorter name up the wrong path')
    def test_the_missing_field_repair_names_the_location(self, name):
        model = msgspec.defstruct('Outer', [('inner', _needs(name)), ('pad', int, 0)])
        payload = msgspec.json.encode({'inner': {}, 'pad': 0})

        _, errors = load_json_with_default(payload, model)
        assert [error.loc for error in errors] == [('inner', name)]
