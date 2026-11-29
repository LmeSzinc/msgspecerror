"""
Field names that spell the path notation, repaired by the default family

The default family repairs by walking the location against the raw data: it
finds the entry an error points at and replaces or deletes it. A field name that
holds `.` or `[` is written into the path as-is, so the blind split cuts it into
several segments, and a walk that follows the cut segments lands somewhere else
or nowhere.

This module pins what the family does with those names, in the places a name can
stand, and the walk reads such a name back from the path text: the text of a
level is matched against the names its model declares, so a name the split cut
in two is put back together before anything is written.

The ordinary names are the control: a name the split reads correctly repairs the
same way as any other.
"""
from typing import Dict, List, Union

import msgspec
import pytest
from msgspec import NODEFAULT, Struct, field
from msgspec.msgpack import encode as msgpack_encode

from msgspecerror import (
    convert_with_default, load_json_with_default, load_msgpack_with_default
)

# Names that each address one field of a struct. A dot is a path separator,
# `[...]` is a dict value placeholder and `[0]` is a position, so most of them are
# cut apart by the split; `[a]` and `x[` are brackets the notation has no meaning
# for and are read back whole. Every one of them is a legal encode name.
NAMES = [
    '',
    '.',
    '..',
    '...',
    '...key',
    '[...]',
    '[0]',
    '[...].x',
    'item.name',
    'item[0]',
    'a.b.c',
    '.leading',
    'trailing.',
    '名字.值',
    '[a]',
    'x[',
    'name]',
    '`',
    ' - at `$',
    'a-b',
]

IDS = [f'{name!r}' for name in NAMES]


def model_with_name(name, default=0):
    """
    A struct whose int field is called `name`, with a sibling field.

    Args:
        name (str): The encode name of the field
        default (int): Default of that field, pass None to make it required

    Returns:
        type: A fresh `Struct` subclass, one class per name so msgspec sees the
            name at class creation
    """
    if default is None:
        class Model(Struct):
            x: int = field(name=name)
            keep: str = 'default'
    else:
        class Model(Struct):
            x: int = field(name=name, default=default)
            keep: str = 'default'
    return Model


class TestTheValueUnderTheName:
    """Only the failing value is defaulted, the rest of the row survives."""

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_at_the_root(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode({name: 'bad', 'keep': 'important'})
        result, errors = load_json_with_default(payload, Model)
        assert result == Model(x=0, keep='important')
        assert [e.loc for e in errors] == [(name,)]
        assert errors[0].loc_resolved is True

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_inside_a_dict_entry(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode({'k': {name: 'bad', 'keep': 'important'}})
        result, errors = load_json_with_default(payload, Dict[str, Model])
        assert result == {'k': Model(x=0, keep='important')}
        assert [e.loc for e in errors] == [('k', name)]
        assert errors[0].loc_resolved is True

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_inside_a_list_item(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode([{name: 'bad', 'keep': 'important'}])
        result, errors = load_json_with_default(payload, List[Model])
        assert result == [Model(x=0, keep='important')]
        assert [e.loc for e in errors] == [(0, name)]
        assert errors[0].loc_resolved is True

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_inside_a_nested_struct(self, name):
        class Inner(Struct):
            x: int = field(name=name, default=0)
            keep: str = 'default'

        class Outer(Struct):
            inner: Inner = field(default_factory=Inner)

        payload = msgspec.json.encode({'inner': {name: 'bad', 'keep': 'important'}})
        result, errors = load_json_with_default(payload, Outer)
        assert result == Outer(inner=Inner(x=0, keep='important'))
        assert [e.loc for e in errors] == [('inner', name)]
        assert errors[0].loc_resolved is True

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_through_msgpack(self, name):
        Model = model_with_name(name)
        payload = msgpack_encode({name: 'bad', 'keep': 'important'})
        result, errors = load_msgpack_with_default(payload, Model)
        assert result == Model(x=0, keep='important')
        assert [e.loc for e in errors] == [(name,)]

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_through_convert(self, name):
        Model = model_with_name(name)
        result, errors = convert_with_default(
            {name: 'bad', 'keep': 'important'}, Model)
        assert result == Model(x=0, keep='important')
        assert [e.loc for e in errors] == [(name,)]


class TestNamesInTheMessageBody:
    """
    A name the message reports outside the path is appended, never split.

    msgspec wraps a missing or an unknown field name in backticks, so the parse
    takes it whole whatever it spells. The repair walk then has the name as one
    segment and needs no text to read it back, which is why these cases work for
    every name.
    """

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_an_unknown_field_is_deleted(self, name):
        class Strict(Struct, forbid_unknown_fields=True):
            keep: str = 'default'

        payload = msgspec.json.encode({'k': {name: 1, 'keep': 'important'}})
        result, errors = load_json_with_default(payload, Dict[str, Strict])
        assert result == {'k': Strict(keep='important')}
        assert [e.loc for e in errors] == [('k', name)]
        assert errors[0].loc_resolved is True

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_a_missing_field_drops_the_entry(self, name):
        """A required field has no default, so the entry it belongs to goes."""
        Model = model_with_name(name, default=None)
        payload = msgspec.json.encode({'k': {}})
        result, errors = load_json_with_default(payload, Dict[str, Model])
        assert result == {}
        assert [e.loc for e in errors] == [('k', name)]
        assert errors[0].loc_resolved is True


class TestPlaceholderLookalikes:
    """A name that spells a placeholder is a name, not a placeholder."""

    @pytest.mark.parametrize('name', ['...', '...key', '[...]'], ids=repr)
    def test_a_name_equal_to_a_placeholder(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode({name: 'bad', 'keep': 'important'})
        result, errors = load_json_with_default(payload, Model)
        assert result == Model(x=0, keep='important')
        assert [e.loc for e in errors] == [(name,)]
        assert errors[0].loc_resolved is True


class TestDeclaredByAUnion:
    """A path names no member, so the walk has to find the one that declares it."""

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_a_member_field(self, name):
        class Dotted(Struct, tag='dotted', tag_field='kind'):
            x: int = field(name=name, default=0)
            keep: str = 'default'

        class Plain(Struct, tag='plain', tag_field='kind'):
            x: int = 0
            keep: str = 'default'

        class Holder(Struct):
            v: Union[Dotted, Plain] = field(default_factory=Plain)

        payload = msgspec.json.encode(
            {'v': {'kind': 'dotted', name: 'bad', 'keep': 'important'}})
        result, errors = load_json_with_default(payload, Holder)
        assert result == Holder(v=Dotted(x=0, keep='important'))
        assert [e.loc for e in errors] == [('v', name)]
        assert errors[0].loc_resolved is True


class TestTwoNamesOnOneText:
    """
    Nothing in the text says which of two names msgspec wrote.

    `a.b` and `a.b.c` both start `$.a.b.c`. A repair that picks one of them would
    be writing at a guess, so the answer is to give up on the row: the caller
    gets the root default and a location whose `loc_resolved` says it was never
    confirmed. Losing the row is honest, losing the wrong entry is not.
    """

    class Ambiguous(Struct):
        long: int = field(name='a.b.c', default=1)
        short: int = field(name='a.b', default=0)
        keep: str = 'default'

    def test_only_one_reading_stands_in_the_data(self):
        """A name the data has no value under is not a reading of the level."""
        payload = msgspec.json.encode({'a.b.c': 'bad', 'keep': 'important'})
        result, errors = load_json_with_default(payload, self.Ambiguous)
        assert result == self.Ambiguous(long=1, short=0, keep='important')
        assert [e.loc for e in errors] == [('a.b.c',)]
        assert errors[0].loc_resolved is True

    def test_both_readings_hold(self):
        """Two entries the model reads through: no write, the row is dropped."""
        payload = msgspec.json.encode({'a.b.c': 'bad', 'a.b': 'bad', 'keep': 'important'})
        result, errors = load_json_with_default(payload, self.Ambiguous)
        assert result == self.Ambiguous()
        assert errors[0].loc_resolved is False


class TestOrdinaryName:
    """The control: a name the split reads correctly is repaired like any other."""

    @pytest.mark.parametrize('name', ['y', 'a-b', 'name]'], ids=repr)
    def test_a_plain_name_keeps_the_entry(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode({name: 'bad', 'keep': 'important'})
        result, errors = load_json_with_default(payload, Model)
        assert result == Model(x=0, keep='important')
        assert [e.loc for e in errors] == [(name,)]
        assert errors[0].loc_resolved is True

    def test_a_required_field_has_no_default_to_fill(self):
        Model = model_with_name('y', default=None)
        result, errors = load_json_with_default(b'{}', Model)
        assert result is NODEFAULT
        assert [e.loc for e in errors] == [('y',)]
