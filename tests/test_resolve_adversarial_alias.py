"""
Field names that spell the path notation, read back by the detail family

msgspec writes a field into a path by its encode name: `.` + name. An encode
name may hold the characters the path uses as syntax, so a name such as
`item.name` is written as `$.item.name` and looks like two levels, a name
`[...]` looks like a dict value placeholder, and a name `[0]` looks like a
position. The blind split sees text only, so it cuts those names apart.

The detail family resolves such a location by reading the path text against the
names the model declares: at each level, the text is asked which declared name
it spells, and the data says whether that name is an entry the model reads
through. This module pins that behaviour for the names that are the worst case
of the notation, in every place a name can stand:

- the field the error is about, at the root and under containers
- a name reported in the message body, a missing or an unknown field
- a name declared by one member of a union
- a name read from the attributes of a source object

Two names can also spell the same text: `a.b` and `a.b.c` both start the text of
`$.a.b.c`. Nothing in the text says which one msgspec meant, so that case has to
answer "not resolved" rather than pick one. An ordinary name is the control: the
walk must treat a name it can not confuse exactly the same way.
"""
from typing import Dict, List, Union

import msgspec
import pytest
from msgspec import Struct, field
from msgspec.msgpack import encode as msgpack_encode

from msgspecerror import (
    ErrorType, convert_with_error_detail, load_json_with_error_detail, load_msgpack_with_error_detail
)

# Every name here is written by msgspec as-is, so every one of them is text a
# reader of the path has to put back together. The ones holding `.` or `[` are
# the names the split cuts, and the rest are odd spellings that must survive the
# walk unchanged: an empty name, a name spelling the separator text, a backtick,
# a name holding a bracket that is not an index.
NAMES = [
    '', '.', '..', '...', '...key', '[...]', '[0]', '[...].x', 'item.name',
    'item[0]', 'a.b.c', '.leading', 'trailing.', '[a]', 'x[', 'name]', '`',
    ' - at `$', 'a-b', '名字.值',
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
    """The error is about a value, so the name is the last segment of the path."""

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_at_the_root(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode({name: 'bad'})
        detail = load_json_with_error_detail(payload, Model)[1]
        assert detail.type is ErrorType.TYPE_MISMATCH
        assert detail.loc == (name,)
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True
        assert detail.error_value == 'bad'

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_inside_a_dict_entry(self, name):
        """A dict value is a placeholder, the name after it is still a name."""
        Model = model_with_name(name)
        payload = msgspec.json.encode({'k': {name: 'bad'}})
        detail = load_json_with_error_detail(payload, Dict[str, Model])[1]
        assert detail.loc == ('k', name)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_inside_a_list_item(self, name):
        """A position is written as `[i]`, a name that spells one is not one."""
        Model = model_with_name(name)
        payload = msgspec.json.encode([{name: 'bad'}])
        detail = load_json_with_error_detail(payload, List[Model])[1]
        assert detail.loc == (0, name)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_two_dicts_deep(self, name):
        """Every level of the text is read against its own model."""
        Model = model_with_name(name)
        payload = msgspec.json.encode({'a': {'b': {name: 'bad'}}})
        detail = load_json_with_error_detail(payload, Dict[str, Dict[str, Model]])[1]
        assert detail.loc == ('a', 'b', name)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_through_msgpack(self, name):
        """msgpack writes the same path text, so it is read the same way."""
        Model = model_with_name(name)
        payload = msgpack_encode({name: 'bad'})
        detail = load_msgpack_with_error_detail(payload, Model)[1]
        assert detail.loc == (name,)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'


class TestNamesInTheMessageBody:
    """
    A missing or an unknown field is named outside the path.

    The name is not read from the text here: msgspec writes it between
    backticks, so the parse appends it as the trailing segment whatever it
    spells. The walk then has one segment the text does not spell, and it must
    not let the text pull that segment apart again.
    """

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_missing_field(self, name):
        Model = model_with_name(name, default=None)
        payload = msgspec.json.encode({'k': {}})
        detail = load_json_with_error_detail(payload, Dict[str, Model])[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == ('k', name)
        assert detail.loc_resolved is True
        # The field is absent, so there is no offending value to collect
        assert detail.error_value_resolved is False

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_unknown_field(self, name):
        class Strict(Struct, forbid_unknown_fields=True):
            keep: str = 'default'

        payload = msgspec.json.encode({'k': {name: 1}})
        detail = load_json_with_error_detail(payload, Dict[str, Strict])[1]
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == ('k', name)
        assert detail.loc_resolved is True
        # The unknown entry is the offending one: msgspec read it
        assert detail.error_value_resolved is True
        assert detail.error_value == 1

    @pytest.mark.parametrize('name', NAMES, ids=IDS)
    def test_a_missing_top_level_field(self, name):
        """The root case: no dict value in front of the name."""
        Model = model_with_name(name, default=None)
        payload = b'{}'
        detail = load_json_with_error_detail(payload, Model)[1]
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == (name,)
        assert detail.loc_resolved is True


class TestPlaceholderLookalikes:
    """
    A name may be the text of a placeholder.

    `[...]` is a dict value placeholder, but a field can be called that, and so
    can a field be called `...` or `...key`. The parse keeps the placeholders as
    markers, so the walk tells a marker from a name that spells the same text.
    """

    @pytest.mark.parametrize('name', ['...', '...key', '[...]'], ids=repr)
    def test_a_name_equal_to_a_placeholder(self, name):
        Model = model_with_name(name)
        payload = msgspec.json.encode({name: 'bad'})
        detail = load_json_with_error_detail(payload, Model)[1]
        assert detail.loc == (name,)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_dict_value_placeholder_next_to_one(self):
        """`$[...].[...]` is a dict value and a field called `[...]`, in order."""
        Model = model_with_name('[...]')
        payload = msgspec.json.encode({'k': {'[...]': 'bad'}})
        detail = load_json_with_error_detail(payload, Dict[str, Model])[1]
        assert detail.loc == ('k', '[...]')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_real_key_named_dots(self):
        """The same text as a dict key is a key, and the walk collects its value."""
        detail = load_json_with_error_detail(b'{"...": "bad"}', Dict[str, int])[1]
        assert detail.loc == ('...',)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'


class TestDeclaredByAUnion:
    """A path names no member, so every member contributes its names."""

    @pytest.mark.parametrize('name', ['a.b', '[...]', 'item[0]', '...'], ids=repr)
    def test_a_member_field(self, name):
        class Dotted(Struct, tag='dotted', tag_field='kind'):
            x: int = field(name=name, default=0)

        class Plain(Struct, tag='plain', tag_field='kind'):
            x: int = 0

        class Holder(Struct):
            v: Union[Dotted, Plain] = field(default_factory=Plain)

        payload = msgspec.json.encode({'v': {'kind': 'dotted', name: 'bad'}})
        detail = load_json_with_error_detail(payload, Holder)[1]
        assert detail.loc == ('v', name)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    @pytest.mark.parametrize('name', ['a.b', '[...]'], ids=repr)
    def test_a_top_level_union(self, name):
        class Dotted(Struct, tag='dotted', tag_field='kind'):
            x: int = field(name=name, default=0)

        class Plain(Struct, tag='plain', tag_field='kind'):
            x: int = 0

        payload = msgspec.json.encode({'kind': 'dotted', name: 'bad'})
        detail = load_json_with_error_detail(payload, Union[Dotted, Plain])[1]
        assert detail.loc == (name,)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'


class TestReadFromAttributes:
    """A source object is addressed by the same names, so the same text is read."""

    @pytest.mark.parametrize('name', ['a.b', '[...]', '名字.值'], ids=repr)
    def test_a_name_on_a_source_object(self, name):
        class Source:
            def __init__(self):
                setattr(self, name, 'bad')

        Model = model_with_name(name)
        detail = convert_with_error_detail(Source(), Model, from_attributes=True)[1]
        assert detail.loc == (name,)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'


class TestTwoNamesOnOneText:
    """
    Nothing in the text says which of two names msgspec wrote.

    `a.b` and `a.b.c` both start `$.a.b.c`, and a walk that picks one of them
    would be guessing. The answer is "not resolved": the location is handed back
    as the split made it, and no value is claimed.
    """

    @pytest.mark.parametrize('name', ['a.b', 'a.b.c'], ids=repr)
    def test_the_one_the_data_holds_is_resolved(self, name):
        """Only one reading stands in the data, so there is nothing to guess."""
        class Ambiguous(Struct):
            long: int = field(name='a.b.c', default=1)
            short: int = field(name='a.b', default=0)

        payload = msgspec.json.encode({name: 'bad'})
        detail = load_json_with_error_detail(payload, Ambiguous)[1]
        assert detail.loc == (name,)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_both_readings_hold(self):
        """Two entries the model reads through: the text can not say which."""
        class Ambiguous(Struct):
            long: int = field(name='a.b.c', default=1)
            short: int = field(name='a.b', default=0)

        payload = msgspec.json.encode({'a.b.c': 'bad', 'a.b': 'bad'})
        detail = load_json_with_error_detail(payload, Ambiguous)[1]
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    @pytest.mark.xfail(strict=True, reason='the walk lands on the shorter name first and gives up')
    def test_a_level_and_a_name_that_spells_it(self):
        """
        The model declares both `a` and `a.b`, and the data holds both keys.

        The error is about the field `a.b`, so the location is `('a.b',)`. The
        walk reads the first segment `a`, finds it in the data, and only then
        fails on `b`; it does not go back and ask whether the text spelled a
        declared name instead. The location it hands back is the split one, and
        it reports it as resolved, which is a confirmation nothing made.
        """
        class RealAndDotted(Struct):
            a: int = field(name='a', default=0)
            dotted: int = field(name='a.b', default=0)

        payload = msgspec.json.encode({'a': 5, 'a.b': 'bad'})
        detail = load_json_with_error_detail(payload, RealAndDotted)[1]
        assert detail.loc == ('a.b',)
        assert detail.loc_resolved is True


class TestOrdinaryName:
    """The control: a name the split reads correctly must not be read again."""

    @pytest.mark.parametrize('model, key', [
        (model_with_name('y'), 'y'),
        (model_with_name('a-b'), 'a-b'),
        (model_with_name('`'), '`'),
    ], ids=['plain', 'hyphen', 'backtick'])
    def test_a_plain_name_behaves_the_same(self, model, key):
        payload = msgspec.json.encode({'k': {key: 'bad'}})
        detail = load_json_with_error_detail(payload, Dict[str, model])[1]
        assert detail.loc == ('k', key)
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'
