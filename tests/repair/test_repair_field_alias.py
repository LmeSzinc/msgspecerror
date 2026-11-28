"""Field names that look like the path notation: empty names and literal dots.

Two separate things live here, and neither may be read from the text of a path:

- `field(name="")` contributes an empty path segment, so `$...` is three empty
  field names. msgspec writes a dict value as `[...]`, never as a bare run of
  dots, so a run of dots is never a placeholder.
- `field(name="...")` / `field(name="...key")` is a real name that happens to
  equal the placeholder text. A location made of such names is concrete, so
  `loc_resolved` must be True even though `'...' in loc` is also True.

The second point has a sharper edge inside a dict entry: the location of an
unknown or a missing field is `('k', '...')`, where the first segment is a
dict value placeholder and the second is a real name. Reading the name as a
placeholder deletes the whole entry `k` instead of the unknown key, which is
silent data loss, so the two are told apart by the error type.
"""
from typing import Dict

import msgspec
import pytest
from msgspec import NODEFAULT, UNSET, Struct, field
from msgspec.msgpack import encode as msgpack_encode

from msgspecerror import (
    convert_with_default,
    load_json_with_default,
    load_json_with_error_detail,
    load_msgpack_with_default,
    parse_msgspec_error,
    resolve_error,
)
from msgspecerror.const import ErrorType

# --- Test Models ---


class EmptyLeaf(Struct):
    value: int = field(name='', default=7)
    keep: str = 'default'


class EmptyMid(Struct):
    child: EmptyLeaf = field(name='', default_factory=EmptyLeaf)
    keep: str = 'default'


class EmptyTop(Struct):
    child: EmptyMid = field(name='', default_factory=EmptyMid)
    keep: str = 'default'


class NeedsDots(Struct):
    x: int = field(name='...')


class NeedsDotsKey(Struct):
    x: int = field(name='...key')


class NeedsName(Struct):
    name: int


class StrictKeep(Struct, forbid_unknown_fields=True):
    keep: str = 'default'


# One optional field, only the name differs: the same error must repair the same
# way whatever the name spells.
class PlainValue(Struct):
    x: int = field(name='y', default=0)


class EmptyValue(Struct):
    x: int = field(name='', default=0)


class DotsValue(Struct):
    x: int = field(name='...', default=0)


class DotsKeyValue(Struct):
    x: int = field(name='...key', default=0)


class BracketValue(Struct):
    x: int = field(name='[...]', default=0)


class ItemNameValue(Struct):
    x: int = field(name='item.name', default=0)


class ItemIndexValue(Struct):
    x: int = field(name='item[0]', default=0)


class EmptyDict(Struct):
    m: Dict[str, int] = field(name='', default_factory=dict)


class EmptyDictMid(Struct):
    child: EmptyDict = field(name='', default_factory=EmptyDict)


class EmptyDictTop(Struct):
    child: EmptyDictMid = field(name='', default_factory=EmptyDictMid)


# --- Empty field names ---


class TestEmptyFieldNamePath:
    """`n` consecutive dots are `n` empty field names, placeholders excluded."""

    @pytest.mark.parametrize('payload, model, expected_loc', [
        (b'{"": "bad"}', EmptyLeaf, ('',)),
        (b'{"": {"": "bad"}}', EmptyMid, ('', '')),
        (b'{"": {"": {"": "bad"}}}', EmptyTop, ('', '', '')),
    ], ids=['one', 'two', 'three'])
    def test_parsed_location(self, payload, model, expected_loc):
        """The parser keeps every empty name, whatever their count."""
        error = _decode_error(payload, model)
        assert parse_msgspec_error(error).loc == expected_loc

    @pytest.mark.parametrize('payload, model, expected_loc', [
        (b'{"": "bad"}', EmptyLeaf, ('',)),
        (b'{"": {"": "bad"}}', EmptyMid, ('', '')),
        (b'{"": {"": {"": "bad"}}}', EmptyTop, ('', '', '')),
    ], ids=['one', 'two', 'three'])
    def test_detail_resolves_the_value(self, payload, model, expected_loc):
        """The walk reaches the offending value, so both flags are True."""
        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.loc == expected_loc
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True
        assert detail.error_value == 'bad'

    @pytest.mark.parametrize('payload, model, expected_loc, expected', [
        (b'{"": "bad", "keep": "important"}', EmptyLeaf, ('',),
         EmptyLeaf(value=7, keep='important')),
        (b'{"": {"": "bad"}, "keep": "important"}', EmptyMid, ('', ''),
         EmptyMid(child=EmptyLeaf(value=7, keep='default'), keep='important')),
        (b'{"": {"": {"": "bad"}}, "keep": "important"}', EmptyTop, ('', '', ''),
         EmptyTop(
             child=EmptyMid(child=EmptyLeaf(value=7, keep='default'), keep='default'),
             keep='important')),
    ], ids=['one', 'two', 'three'])
    def test_repair_keeps_the_siblings(self, payload, model, expected_loc, expected):
        """Only the failing field is defaulted, the rest of the row survives."""
        result, errors = load_json_with_default(payload, model)
        assert result == expected
        assert [e.loc for e in errors] == [expected_loc]

    def test_three_levels_through_convert(self):
        """The in-memory family walks the same path."""
        data = {'': {'': {'': 'bad'}}, 'keep': 'important'}
        result, errors = convert_with_default(data, EmptyTop)
        assert result == EmptyTop(
            child=EmptyMid(child=EmptyLeaf(value=7, keep='default'), keep='default'),
            keep='important')
        assert errors[0].loc == ('', '', '')

    def test_three_levels_through_msgpack(self):
        """msgpack writes the same path text, so it is repaired the same way."""
        payload = msgpack_encode({'': {'': {'': 'bad'}}, 'keep': 'important'})
        result, errors = load_msgpack_with_default(payload, EmptyTop)
        assert result.keep == 'important'
        assert errors[0].loc == ('', '', '')

    def test_a_dict_value_after_empty_names_is_still_a_placeholder(self):
        """`[...]` stays a placeholder even next to a run of dots."""
        payload = b'{"": {"": {"": {"k": "bad"}}}}'
        detail = load_json_with_error_detail(payload, EmptyDictTop)[1]
        assert detail.loc == ('', '', '', 'k')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

        result, errors = load_json_with_default(payload, EmptyDictTop)
        assert result == EmptyDictTop(child=EmptyDictMid(child=EmptyDict(m={})))
        assert [e.loc for e in errors] == [('', '', '', 'k')]


# --- Literal `...` / `...key` field names ---


class TestLiteralPlaceholderFieldName:
    """A field whose name is the placeholder text is still a concrete name."""

    @pytest.mark.parametrize('payload, model, expected_loc', [
        (b'{}', NeedsDots, ('...',)),
        (b'{}', NeedsDotsKey, ('...key',)),
    ], ids=['dots', 'dots-key'])
    def test_missing_field(self, payload, model, expected_loc):
        """The message names the field, so the location is concrete."""
        detail = load_json_with_error_detail(payload, model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == expected_loc
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is False

    @pytest.mark.parametrize('payload, expected_loc', [
        (b'{"...": 1}', ('...',)),
        (b'{"...key": 1}', ('...key',)),
    ], ids=['dots', 'dots-key'])
    def test_unknown_field(self, payload, expected_loc):
        """A key named `...` is deleted like any other unknown key."""
        detail = load_json_with_error_detail(payload, StrictKeep)[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == expected_loc
        assert detail.loc_resolved is True

        result, errors = load_json_with_default(payload, StrictKeep)
        assert result == StrictKeep(keep='default')
        assert errors[0].loc == expected_loc

    def test_missing_required_field_gives_up(self):
        """A required field has no default, so the repair can not invent one."""
        result, errors = load_json_with_default(b'{}', NeedsDots)
        assert result is NODEFAULT
        assert errors[0].loc == ('...',)

    def test_a_placeholder_before_the_name_is_still_unresolved(self):
        """Only the trailing name is literal; the prefix may hold a placeholder."""
        error = parse_msgspec_error('Object missing required field `name` - at `$[...]`')
        detail = resolve_error(error, {'k': {}}, Dict[str, Dict[str, int]])
        assert detail.loc == ('...', 'name')
        assert detail.loc_resolved is False

    def test_a_real_dict_key_named_dots_resolves(self):
        """The same text as a dict key is resolved by the walk."""
        error = parse_msgspec_error('Expected `int`, got `str` - at `$[...]`')
        detail = resolve_error(error, {'...': 'bad'}, Dict[str, int])
        assert detail.loc == ('...',)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'


class TestPlaceholderNameInsideDictEntry:
    """
    A real name `...` / `...key` as the tail of a location whose prefix is a
    dict value placeholder.

    `('k', '...')` reads as two placeholders to anything that compares text, and
    the repair then drops the whole entry `k` instead of the unknown key inside
    it. Every case here is also run with an ordinary name, so a regression shows
    up as a difference in the result rather than as an assertion on an
    implementation detail.
    """

    NAMES = ['...', '...key', 'extra']

    @pytest.mark.parametrize('name', NAMES)
    def test_unknown_field_keeps_the_entry(self, name):
        payload = msgspec.json.encode({'k': {name: 1}})
        detail = load_json_with_error_detail(payload, Dict[str, StrictKeep])[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == ('k', name)
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

        result, errors = load_json_with_default(payload, Dict[str, StrictKeep])
        assert result == {'k': StrictKeep(keep='default')}
        assert [e.loc for e in errors] == [('k', name)]

    @pytest.mark.parametrize('name', NAMES)
    def test_unknown_field_two_dicts_deep(self, name):
        payload = msgspec.json.encode({'a': {'b': {name: 1}}})
        result, errors = load_json_with_default(payload, Dict[str, Dict[str, StrictKeep]])
        assert result == {'a': {'b': StrictKeep(keep='default')}}
        assert [e.loc for e in errors] == [('a', 'b', name)]

    @pytest.mark.parametrize('name', NAMES)
    def test_unknown_field_inside_a_list_item(self, name):
        payload = msgspec.json.encode([{name: 1}])
        result, errors = load_json_with_default(payload, list[StrictKeep])
        assert result == [StrictKeep(keep='default')]
        assert [e.loc for e in errors] == [(0, name)]

    @pytest.mark.parametrize('name, model', [
        ('...', NeedsDots), ('...key', NeedsDotsKey), ('name', NeedsName),
    ])
    def test_missing_field_matches_an_ordinary_name(self, name, model):
        payload = msgspec.json.encode({'k': {}})
        detail = load_json_with_error_detail(payload, Dict[str, model])[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == ('k', name)
        assert detail.loc_resolved is True
        # A required field has no default, so the entry is dropped either way
        assert detail.error_value_resolved is False

        result, errors = load_json_with_default(payload, Dict[str, model])
        assert result == {}
        assert [e.loc for e in errors] == [('k', name)]


class TestNamesWithPathMetachars:
    """
    A field name that holds a path metachar, with an invalid value under it.

    msgspec writes the name verbatim into the path, so `item.name` looks like two
    names and `[...]` looks like a dict value. The splitter sees text only, so it
    cannot tell a name from syntax, and the location it produces is not the one
    msgspec meant.

    Neither family can fix that yet, so what is checked here is that the flags do
    not claim otherwise: the location is handed back as parsed, and `loc_resolved`
    is False because the walk did not establish it as the failing entry.

    The ordinary-name case is the control: it is what a correct parse looks like.
    """

    CONTROL = [
        (PlainValue, 'y', ('k', 'y')),
        (EmptyValue, '', ('k', '')),
    ]

    METACHAR = [
        (DotsValue, '...'),
        (DotsKeyValue, '...key'),
        (BracketValue, '[...]'),
        (ItemNameValue, 'item.name'),
        (ItemIndexValue, 'item[0]'),
    ]

    @pytest.mark.parametrize('model, key, expected_loc', CONTROL)
    def test_the_control_names_keep_the_entry(self, model, key, expected_loc):
        payload = msgspec.json.encode({'k': {key: 'bad'}})
        detail = load_json_with_error_detail(payload, Dict[str, model])[1]
        assert detail.loc == expected_loc
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

        result, errors = load_json_with_default(payload, Dict[str, model])
        assert result == {'k': model(x=0)}
        assert [e.loc for e in errors] == [expected_loc]

    @pytest.mark.parametrize('model, key', METACHAR)
    def test_a_metachar_name_is_not_claimed_as_resolved(self, model, key):
        """The location is the parse of the text, and the flags say so honestly."""
        payload = msgspec.json.encode({'k': {key: 'bad'}})
        detail = load_json_with_error_detail(payload, Dict[str, model])[1]
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False
        assert detail.error_value is UNSET

    @pytest.mark.parametrize('model, key', METACHAR)
    @pytest.mark.xfail(strict=True, reason='neither family walks a name that holds a metachar')
    def test_a_metachar_name_keeps_the_entry(self, model, key):
        payload = msgspec.json.encode({'k': {key: 'bad'}})
        expected_loc = ('k', key)

        detail = load_json_with_error_detail(payload, Dict[str, model])[1]
        assert detail.loc == expected_loc

        result, errors = load_json_with_default(payload, Dict[str, model])
        assert result == {'k': model(x=0)}
        assert [e.loc for e in errors] == [expected_loc]


def _decode_error(payload, model):
    """Return the msgspec message of the first validation error of `payload`."""
    try:
        msgspec.json.decode(payload, type=model)
    except msgspec.ValidationError as exc:
        return str(exc)
    raise AssertionError(f'{payload!r} did not fail {model}')
