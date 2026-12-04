"""Tests for `resolve_error` and `ErrorInfoDetail`."""
from typing import ClassVar, Dict, Final, Generic, List, NewType, Optional, Set, Tuple, TypeVar, Union

import msgspec
import pytest
from msgspec import NODEFAULT, UNSET, Struct, ValidationError, convert, field
from typing_extensions import Annotated

from msgspecerror import (
    ErrorInfo, ErrorInfoDetail, convert_with_error_detail, load_json_with_error_detail, load_msgpack_with_error_detail,
    parse_msgspec_error, resolve_error
)
from msgspecerror.const import ErrorType, MSGSPEC_0_23_PLUS
from msgspecerror.parse_error import _has_placeholder

# --- Test Models ---


class Req(Struct, forbid_unknown_fields=True):
    a: int
    b: str = ''


class Box(Struct):
    inner: Req
    tag: str = 't'


class Item(Struct):
    amount: int = 0


class Inventory(Struct):
    items: Dict[str, Item] = {}


class Doc(Struct):
    """All fields have a default, so a missing one is reported by its name."""
    upper: str = ''
    amount: int = 0


class DocOuter(Struct):
    """One level of nesting, so a value is judged where it sits."""
    inner: Doc = field(default_factory=Doc)


class SourceDoc:
    """A source object `from_attributes` reads: it holds the fields `Doc` declares."""
    upper = 'u'
    amount = 1


T = TypeVar('T')


class GenericBox(Struct, Generic[T]):
    value: T


class GenericInner(Struct):
    n: int


class GenericOuter(Struct):
    box: GenericBox[GenericInner]


class GenericDictBox(Struct):
    box: GenericBox[Dict[str, int]]


class TaggedA(Struct, tag='a'):
    x: Dict[str, int] = {}


class TaggedB(Struct, tag='b'):
    x: Dict[str, int] = {}


class TaggedOther(Struct, tag='other'):
    y: Dict[str, int] = {}


class Renamed(Struct, rename='camel'):
    some_field: int = 0


class RenamedOuter(Struct):
    inner: Renamed


class ItemNameValue(Struct):
    x: int = field(name='item.name', default=0)


class ItemIndexValue(Struct):
    x: int = field(name='item[0]', default=0)


class DotsValue(Struct):
    x: int = field(name='...', default=0)


class DotsKeyValue(Struct):
    x: int = field(name='...key', default=0)


class BracketValue(Struct):
    x: int = field(name='[...]', default=0)


class DottedInner(Struct):
    x: int = field(name='c.d', default=0)


class DottedOuter(Struct):
    inner: DottedInner = field(name='a.b', default_factory=DottedInner)


class DottedLeaf(Struct):
    x: int = field(name='e.f', default=0)


class DottedMid(Struct):
    leaf: DottedLeaf = field(name='c.d', default_factory=DottedLeaf)


class DottedTop(Struct):
    mid: DottedMid = field(name='a.b', default_factory=DottedMid)


class DottedStrict(Struct, forbid_unknown_fields=True):
    keep: str = 'default'


class DottedStrictOuter(Struct):
    inner: DottedStrict = field(name='a.b', default_factory=DottedStrict)


class DottedRequired(Struct):
    x: int = field(name='c.d')


class DottedRequiredOuter(Struct):
    inner: DottedRequired = field(name='a.b')


class AmbiguousInner(Struct):
    c: int = 0


class AmbiguousName(Struct):
    """Two declared names, one spelling the other plus a segment."""

    x: AmbiguousInner = field(name='a.b', default_factory=AmbiguousInner)
    y: int = field(name='a.b.c', default=0)


class UnionDottedMember(Struct, tag='dotted', tag_field='kind'):
    x: int = field(name='a.b')


class UnionPlainMember(Struct, tag='plain', tag_field='kind'):
    x: int = 0


class UnionName(Struct):
    """A union whose member declares a name that spells two segments."""

    v: Union[UnionDottedMember, UnionPlainMember]


def resolve(model, data):
    """Convert `data` into `model`, then resolve the resulting error."""
    try:
        convert(data, type=model)
    except ValidationError as e:
        error = parse_msgspec_error(e)
    else:
        raise AssertionError('data is expected to fail validation')
    detail = resolve_error(error, data, model)
    assert_invariants(detail)
    return detail


def assert_invariants(detail):
    """The three invariants of every delivered ErrorInfoDetail."""
    assert isinstance(detail, ErrorInfoDetail)
    # A value can only be collected by walking the whole path. The other
    # direction does not hold: a location that could not be verified is reported
    # with `loc_resolved=False` even when it holds no placeholder text, so the
    # flag must never be inferred from the segments.
    assert detail.error_value_resolved in (True, False)
    if not detail.error_value_resolved:
        assert detail.error_value is UNSET
    assert (not detail.error_value_resolved) or detail.loc_resolved


def assert_json_encodable(detail):
    """A detail is taken to logging, so json must accept it."""
    encoded = msgspec.json.encode(detail)
    assert encoded.startswith(b'{"msg":')


def assert_loc_segments(loc):
    """A delivered location holds int / str segments only, bool is not an int."""
    assert isinstance(loc, tuple)
    for segment in loc:
        assert isinstance(segment, (int, str))
        assert not isinstance(segment, bool)


class TestErrorInfoDetail:
    def test_is_error_info(self):
        detail = ErrorInfoDetail(msg='m', type=ErrorType.TYPE_MISMATCH)
        assert isinstance(detail, ErrorInfo)

    def test_defaults(self):
        detail = ErrorInfoDetail(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',))
        assert detail.error_value is UNSET
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    def test_fields(self):
        names = [f.name for f in msgspec.structs.fields(ErrorInfoDetail)]
        assert names == ['msg', 'type', 'loc', 'ctx', 'error_value',
                         'loc_resolved', 'error_value_resolved']

    def test_flags_are_writable(self):
        """They are plain fields, the library doesn't attempt to protect them."""
        detail = ErrorInfoDetail(msg='m', type=ErrorType.TYPE_MISMATCH)
        detail.loc_resolved = True
        detail.error_value_resolved = True
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_json_omits_defaults(self):
        detail = ErrorInfoDetail(msg='m', type=ErrorType.MISSING_FIELD, loc=('a',))
        assert msgspec.json.encode(detail) == (
            b'{"msg":"m","type":"MISSING_FIELD","loc":["a"],"ctx":{}}'
        )

    def test_json_keeps_true_flags(self):
        detail = ErrorInfoDetail(
            msg='m', type=ErrorType.TYPE_MISMATCH, loc=('k',), error_value='bad',
            loc_resolved=True, error_value_resolved=True,
        )
        encoded = msgspec.json.encode(detail)
        assert b'"error_value":"bad"' in encoded
        assert b'"loc_resolved":true' in encoded
        assert b'"error_value_resolved":true' in encoded

    def test_json_round_trip(self):
        detail = ErrorInfoDetail(
            msg='m', type=ErrorType.TYPE_MISMATCH, loc=('k',), error_value='bad',
            loc_resolved=True, error_value_resolved=True,
        )
        decoded = msgspec.json.decode(msgspec.json.encode(detail), type=ErrorInfoDetail)
        assert decoded == detail

    def test_not_equal_to_error_info(self):
        detail = ErrorInfoDetail(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',))
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',))
        assert detail != error
        assert error != detail


class TestHasPlaceholder:
    @pytest.mark.parametrize('loc, expected', [
        ((), False),
        (('a',), False),
        ((1,), False),
        (('a', 0), False),
        (('...',), True),
        (('...key',), True),
        (('a', '...'), True),
        (('...', 'a'), True),
        (('...', 0, '...key'), True),
    ])
    def test_has_placeholder(self, loc, expected):
        assert _has_placeholder(loc) is expected

    def test_unhashable_segment(self):
        """A corrupted loc segment must not raise here."""
        assert _has_placeholder((['x'],)) is False


class TestResolveDictValue:
    def test_top_level_dict(self):
        detail = resolve(Dict[str, int], {'k': 'x'})
        assert detail.loc == ('k',)
        assert detail.error_value == 'x'
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_nested_dict(self):
        detail = resolve(Dict[str, Dict[str, int]], {'a': {'b': 'x'}})
        assert detail.loc == ('a', 'b')
        assert detail.error_value == 'x'

    def test_placeholder_then_index(self):
        detail = resolve(Dict[str, List[int]], {'k': [1, 'x']})
        assert detail.loc == ('k', 1)
        assert detail.error_value == 'x'

    def test_placeholder_then_field(self):
        detail = resolve(Inventory, {'items': {'apple': {'amount': 'ABC'}}})
        assert detail.loc == ('items', 'apple', 'amount')
        assert detail.error_value == 'ABC'

    def test_first_failing_key_wins(self):
        detail = resolve(Dict[str, int], {'first': 'x', 'second': 'y'})
        assert detail.loc == ('first',)
        assert detail.error_value == 'x'

    def test_non_str_keys(self):
        detail = resolve(Dict[int, str], {1: 5})
        assert detail.loc == (1,)
        assert detail.error_value == 5

    def test_union_with_dict(self):
        detail = resolve(Union[Dict[str, int], List[int]], {'k': 'x'})
        assert detail.loc == ('k',)
        assert detail.error_value == 'x'

    def test_nested_union(self):
        detail = resolve(Dict[str, Union[str, List[int]]], {'v': [1, 'x']})
        assert detail.loc == ('v', 1)
        assert detail.error_value == 'x'

    def test_no_failing_key(self):
        """A loc that doesn't match the data can not be resolved."""
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',))
        detail = resolve_error(error, {'a': 1}, Dict[str, int])
        assert detail.error_value is UNSET
        assert detail.loc == ('...',)
        assert detail.loc_resolved is False


class TestResolveDictKey:
    def test_top_level_key(self):
        detail = resolve(Dict[str, int], {1: 'x'})
        assert detail.loc == (1,)
        assert detail.error_value == 1

    def test_nested_key(self):
        detail = resolve(Dict[str, Dict[str, int]], {'a': {1: 'x'}})
        assert detail.loc == ('a', 1)
        assert detail.error_value == 1

    def test_int_key_model(self):
        detail = resolve(Dict[int, str], {'x': 'v'})
        assert detail.loc == ('x',)
        assert detail.error_value == 'x'

    def test_key_placeholder_not_last(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...key', 'x'))
        detail = resolve_error(error, {1: 'v'}, Dict[int, str])
        assert detail.error_value is UNSET
        assert detail.loc == ('...key', 'x')
        assert detail.loc_resolved is False


class TestResolveLiteralPlaceholderKey:
    """A dict key can be the literal text of a placeholder.

    `'...'` and `'...key'` are ordinary strings, a data mapping is free to use
    them as keys. Such a key is a real key: the location points at one concrete
    entry, so it is resolved, and the value under it is obtained.
    """

    @pytest.mark.parametrize('key', ['...', '...key'])
    def test_dict_value_under_a_literal_key(self, key):
        detail = resolve(Dict[str, int], {key: 'x'})
        assert detail.loc == (key,)
        assert detail.error_value == 'x'
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    @pytest.mark.parametrize('key', ['...', '...key'])
    def test_literal_key_under_a_dict_value(self, key):
        detail = resolve(Dict[str, Dict[str, int]], {'outer': {key: 'x'}})
        assert detail.loc == ('outer', key)
        assert detail.error_value == 'x'
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_literal_key_is_walked_further(self):
        """The literal key is an intermediate segment, not the last one."""
        detail = resolve(Dict[str, Dict[int, str]], {'...': {'k': 'x'}})
        assert detail.loc == ('...', 'k')
        assert detail.error_value == 'k'
        assert detail.loc_resolved is True

    def test_every_segment_is_a_literal_key(self):
        detail = resolve(Dict[str, Dict[str, int]], {'...': {'...': 'x'}})
        assert detail.loc == ('...', '...')
        assert detail.error_value == 'x'
        assert detail.loc_resolved is True

    def test_a_literal_key_elsewhere_does_not_affect_the_location(self):
        """A valid entry named `...` is skipped, the failing key is reported."""
        detail = resolve(Dict[str, int], {'...': 1, 'bad': 'x'})
        assert detail.loc == ('bad',)
        assert detail.error_value == 'x'

    def test_second_walk_returns_the_same_object(self):
        """A resolved detail is idempotent even when its loc reads as `...`."""
        data = {'...': 'x'}
        detail = resolve(Dict[str, int], data)
        assert resolve_error(detail, data, Dict[str, int]) is detail

    def test_an_unresolvable_location_keeps_the_flag_false(self):
        """`loc_resolved` is False only when the placeholder was kept."""
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',))
        detail = resolve_error(error, {'ok': 1}, Dict[str, int])
        assert detail.loc == ('...',)
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    @pytest.mark.parametrize('key', ['...', '...key'])
    def test_a_walk_that_cannot_confirm_keeps_the_carried_flag(self, key):
        """The flag belongs to the walk that produced the location.

        A second `resolve_error()` against data where nothing fails can not
        confirm anything. The location was resolved when it was produced and its
        key only reads like a placeholder, so the flag is not revoked.
        """
        class Inner(Struct):
            a: int

        detail = convert_with_error_detail({key: {}}, Dict[str, Inner])[1]
        assert detail.loc == (key, 'a')
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is False

        again = resolve_error(detail, {key: {'a': 1}}, Dict[str, Inner])
        assert again.loc == (key, 'a')
        assert again.loc_resolved is True
        assert again.error_value_resolved is False
        assert_invariants(again)


class TestResolveNoPlaceholder:
    def test_struct_field(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',))
        detail = resolve_error(error, {'a': 'bad'}, Req)
        assert detail.loc == ('a',)
        assert detail.error_value == 'bad'

    def test_error_info_is_upgraded_to_detail(self):
        """An ErrorInfo is never returned as is, a detail is built from it."""
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',))
        detail = resolve_error(error, {'a': 'bad'}, Req)
        assert isinstance(detail, ErrorInfoDetail)
        assert detail.loc == ('a',)
        assert detail.error_value == 'bad'

    def test_resolved_detail_is_returned_as_is(self):
        detail = resolve(Dict[str, int], {'k': 'x'})
        assert resolve_error(detail, {'k': 'x'}, Dict[str, int]) is detail

    def test_list_index(self):
        detail = resolve(Tuple[int, str], [1, 2])
        assert detail.loc == (1,)
        assert detail.error_value == 2

    def test_root_error(self):
        detail = resolve(int, 'abc')
        assert detail.loc == ()
        assert detail.error_value == 'abc'
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_missing_field(self):
        detail = resolve(Req, {})
        assert detail.loc == ('a',)
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False

    def test_nested_missing_field(self):
        detail = resolve(Box, {'inner': {}})
        assert detail.loc == ('inner', 'a')
        assert detail.error_value is UNSET

    def test_unknown_field(self):
        detail = resolve(Req, {'a': 1, 'z': 2})
        assert detail.loc == ('z',)
        assert detail.error_value == 2

    def test_set_not_indexable(self):
        """The walk stops at a set: the path stays, the location is not confirmed."""
        detail = resolve(Set[int], {1, 'x'})
        assert len(detail.loc) == 1
        # msgspec reports a position of the array it decoded the set from, and a
        # set can not be indexed to reach that item, so nothing here is verified
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False


class TestInputContract:
    def test_input_error_not_modified(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',))
        resolve_error(error, {'k': 'x'}, Dict[str, int])
        assert error.loc == ('...',)

    def test_input_data_not_modified(self):
        data = {'items': {'apple': {'amount': 'ABC'}}}
        snapshot = msgspec.json.encode(data)
        resolve(Inventory, data)
        assert msgspec.json.encode(data) == snapshot

    def test_validation_error_input(self):
        try:
            convert({'k': 'x'}, type=Dict[str, int])
        except ValidationError as e:
            detail = resolve_error(e, {'k': 'x'}, Dict[str, int])
        assert detail.loc == ('k',)
        assert detail.error_value == 'x'

    def test_str_input(self):
        detail = resolve_error(
            'Expected `int`, got `str` - at `$[...]`', {'k': 'x'}, Dict[str, int])
        assert detail.loc == ('k',)
        assert detail.error_value == 'x'

    def test_decoder_equals_model(self):
        payload = {'k': 'x'}
        from_model = resolve(Dict[str, int], payload)
        from_decoder = resolve_error(
            ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',)),
            payload, msgspec.json.Decoder(Dict[str, int]))
        assert from_decoder.loc == from_model.loc
        assert from_decoder.error_value == from_model.error_value

    def test_msgpack_decoder_equals_model(self):
        payload = {'k': 'x'}
        detail = resolve_error(
            ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',)),
            payload, msgspec.msgpack.Decoder(Dict[str, int]))
        assert detail.loc == ('k',)
        assert detail.error_value == 'x'

    def test_idempotent(self):
        detail = resolve(Dict[str, int], {'k': 'x'})
        again = resolve_error(detail, {'k': 'x'}, Dict[str, int])
        assert again is detail

    def test_half_resolved_struct_is_walked_again(self):
        """A concrete struct path without a value is resolved again."""
        error = ErrorInfoDetail(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',),
                                loc_resolved=True)
        detail = resolve_error(error, {'a': 'bad'}, Req)
        assert detail.loc == ('a',)
        assert detail.error_value == 'bad'
        assert detail.error_value_resolved is True

    def test_half_resolved_dict_keeps_loc(self):
        """A resolved dict key can not be walked again, `...` is gone.

        With `('k',)` and a `Dict` model there is no way to tell the segment is
        a dict key rather than a struct field, so the location is kept and the
        value stays unavailable.
        """
        error = ErrorInfoDetail(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('k',),
                                loc_resolved=True)
        detail = resolve_error(error, {'k': 'x'}, Dict[str, int])
        assert detail.loc == ('k',)
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False
        assert_invariants(detail)

    def test_msg_type_and_ctx_are_kept(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',))
        detail = resolve_error(error, {'k': 'x'}, Dict[str, int])
        assert detail.msg == 'm'
        assert detail.type is ErrorType.TYPE_MISMATCH
        assert detail.ctx == error.ctx


class TestMarkOnce:
    """A message is parsed once, whoever asks for its path."""

    def _count_parses(self, monkeypatch, module):
        calls = []
        real = module._parse_error_path

        def counting(msg):
            calls.append(msg)
            return real(msg)

        monkeypatch.setattr(module, '_parse_error_path', counting)
        return calls

    def test_a_message_is_read_once(self, monkeypatch):
        """The location and the path text come from one parse of the message."""
        import msgspecerror.parse_error as parse_error_mod

        calls = self._count_parses(monkeypatch, parse_error_mod)
        msg = 'Expected `int`, got `str` - at `$.a`'

        resolve_error(msg, {'a': 1}, Dict[str, int])

        assert calls.count(msg) == 1

    def test_a_caller_error_is_read_once_for_its_text(self, monkeypatch):
        """An `ErrorInfo` carries no text, so its message is read for one."""
        import msgspecerror.with_error as we

        calls = self._count_parses(monkeypatch, we)
        msg = 'Expected `int`, got `str` - at `$[...]`'
        error = ErrorInfo(msg=msg, type=ErrorType.TYPE_MISMATCH, loc=('...',))

        detail = resolve_error(error, {'k': 'x'}, Dict[str, int])

        assert detail.loc == ('k',)
        assert detail.error_value == 'x'
        assert calls.count(msg) == 1

    def test_the_text_of_another_path_is_not_used(self):
        """A hand-built location and its message may describe different paths.

        Reading the name `a.b` out of the message here would resolve the path
        to an entry the message never named, so a text that does not spell the
        location handed over is dropped.
        """
        error = ErrorInfo(
            msg='Expected `int`, got `str` - at `$.a.b.c.d`',
            type=ErrorType.TYPE_MISMATCH, loc=('a.b', 'x'))

        detail = resolve_error(error, {'a.b': {'c.d': 'bad'}}, DottedOuter)

        assert detail.loc == ('a.b', 'x')
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    def test_no_marker_is_written_for_a_field_named_like_one(self):
        """A missing field named `...` keeps its name through the walk."""
        error = ErrorInfo(
            msg='Object missing required field `...`',
            type=ErrorType.MISSING_FIELD, loc=('...',))

        detail = resolve_error(error, {}, Dict[str, int])

        # The name is a name: the walk keeps it, and the entry it could not
        # collect carries no value. A dict declares no field, so the walk has no
        # level to confirm the name against: the location stays unconfirmed
        assert detail.loc == ('...',)
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET


class TestResolveNestedDictKey:
    """`...key` can follow a `...`, the key is always the last segment."""

    def test_key_under_a_dict_value(self):
        detail = resolve(Dict[str, Dict[str, int]], {'a': {1: 'x'}})
        assert detail.loc == ('a', 1)
        assert detail.error_value == 1
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_key_two_dict_values_deep(self):
        model = Dict[str, Dict[str, Dict[str, int]]]
        detail = resolve(model, {'a': {'b': {1: 'x'}}})
        assert detail.loc == ('a', 'b', 1)
        assert detail.error_value == 1

    def test_key_value_is_the_key_not_the_value(self):
        """For a `...key` error the offending value is the key itself."""
        detail = resolve(Dict[str, Dict[str, str]], {'a': {1: 'kept'}})
        assert detail.loc == ('a', 1)
        assert detail.error_value == 1


class TestResolveWrappedModels:
    """Annotated / NewType / Final / Optional wrap the dict typehint."""

    @pytest.mark.parametrize('model', [
        Annotated[Dict[str, int], msgspec.Meta()],
        NewType('WrappedDict', Dict[str, int]),
        Final[Dict[str, int]],
        Optional[Dict[str, int]],
        Union[List[int], Dict[str, int]],
    ], ids=['annotated', 'newtype', 'final', 'optional', 'union-second-member'])
    def test_placeholder_is_resolved(self, model):
        detail = resolve(model, {'k': 'x'})
        assert detail.loc == ('k',)
        assert detail.error_value == 'x'

    def test_annotated_dict_value(self):
        model = Dict[str, Annotated[int, msgspec.Meta(ge=18)]]
        detail = resolve(model, {'k': 10})
        assert detail.loc == ('k',)
        assert detail.error_value == 10


class TestResolveGenericStruct:
    """A parametrized generic struct keeps its parameters on the walk."""

    def test_generic_field_type(self):
        detail = resolve(GenericOuter, {'box': {'value': {'n': 'bad'}}})
        assert detail.loc == ('box', 'value', 'n')
        assert detail.error_value == 'bad'

    def test_generic_dict_value(self):
        detail = resolve(GenericDictBox, {'box': {'value': {'k': 'bad'}}})
        assert detail.loc == ('box', 'value', 'k')
        assert detail.error_value == 'bad'


class TestResolveTaggedUnion:
    """The tag picks the union member when several members share a field name."""

    @pytest.mark.parametrize('tag', ['a', 'b'])
    def test_same_field_on_both_members(self, tag):
        detail = resolve(Union[TaggedA, TaggedB], {'type': tag, 'x': {'k': 'bad'}})
        assert detail.loc == ('x', 'k')
        assert detail.error_value == 'bad'

    def test_unknown_tag_reports_the_tag_field(self):
        """The tag field is named, but no union member declares it."""
        detail = resolve(Union[TaggedA, TaggedB], {'type': 'zzz', 'x': {'k': 'bad'}})
        assert detail.loc == ('type',)
        assert detail.error_value is UNSET
        # The walk can not follow a member the tag does not name, so it never
        # reaches the location msgspec reported
        assert detail.loc_resolved is False

    def test_distinct_field_names(self):
        detail = resolve(Union[TaggedA, TaggedOther], {'type': 'other', 'y': {'k': 'bad'}})
        assert detail.loc == ('y', 'k')
        assert detail.error_value == 'bad'


class TestResolveRenamedField:
    """A struct field is reported by its serialized name, and located by it."""

    def test_camel_case_field(self):
        detail = resolve(Renamed, {'someField': 'bad'})
        assert detail.loc == ('someField',)
        assert detail.error_value == 'bad'

    def test_nested_camel_case_field(self):
        detail = resolve(RenamedOuter, {'inner': {'someField': 'bad'}})
        assert detail.loc == ('inner', 'someField')
        assert detail.error_value == 'bad'


class TestResolveNameHoldingPathSyntax:
    """A field name that spells the path syntax is read from the message text.

    The location is split without a model, so `item.name` comes back as two
    segments. The walk hands the text and the names the model declares to the
    path parser, which says which of them the text spells, and the reading is
    then walked against the data. Nothing here asks the model to validate: a
    reading either names an entry the walk can stand in or it is dropped.
    """

    def test_a_name_holding_a_dot_is_one_segment(self):
        detail = resolve(Dict[str, ItemNameValue], {'k': {'item.name': 'bad'}})
        assert detail.loc == ('k', 'item.name')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_name_holding_an_index_is_one_segment(self):
        detail = resolve(Dict[str, ItemIndexValue], {'k': {'item[0]': 'bad'}})
        assert detail.loc == ('k', 'item[0]')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_name_equal_to_the_placeholder_text(self):
        detail = resolve(Dict[str, DotsValue], {'k': {'...': 'bad'}})
        assert detail.loc == ('k', '...')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_name_equal_to_the_key_placeholder_text(self):
        detail = resolve(Dict[str, DotsKeyValue], {'k': {'...key': 'bad'}})
        assert detail.loc == ('k', '...key')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_name_equal_to_a_bracket_name(self):
        detail = resolve(Dict[str, BracketValue], {'k': {'[...]': 'bad'}})
        assert detail.loc == ('k', '[...]')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_two_levels_of_such_names(self):
        detail = resolve(DottedOuter, {'a.b': {'c.d': 'bad'}})
        assert detail.loc == ('a.b', 'c.d')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_three_levels_of_such_names(self):
        detail = resolve(DottedTop, {'a.b': {'c.d': {'e.f': 'bad'}}})
        assert detail.loc == ('a.b', 'c.d', 'e.f')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_missing_field_under_such_a_name(self):
        detail = resolve(DottedRequiredOuter, {'a.b': {}})
        assert detail.type is ErrorType.MISSING_FIELD
        assert detail.loc == ('a.b', 'c.d')

    def test_an_unknown_field_under_such_a_name(self):
        detail = resolve(DottedStrictOuter, {'a.b': {'keep': 'v', 'extra': 1}})
        assert detail.type is ErrorType.UNKNOWN_FIELD
        assert detail.loc == ('a.b', 'extra')

    def test_a_name_declared_by_a_union_member(self):
        """A path names no union member, so the level reads every member."""
        detail = resolve(UnionName, {'v': {'kind': 'dotted', 'a.b': 'bad'}})
        assert detail.loc == ('v', 'a.b')
        assert detail.loc_resolved is True
        assert detail.error_value == 'bad'

    def test_a_plain_path_is_still_walked(self):
        detail = resolve(Box, {'inner': {'a': 'bad'}})
        assert detail.loc == ('inner', 'a')
        assert detail.loc_resolved is True

    def test_two_readings_are_not_claimed(self):
        """Both `a.b` and `a.b.c` are declared and held, so the text alone can
        not say which one msgspec meant."""
        detail = resolve(AmbiguousName, {'a.b': {'c': 'bad'}, 'a.b.c': 'bad'})
        assert detail.loc_resolved is False


class TestDeliveryInvariants:
    """Every delivered ErrorInfoDetail keeps its three invariants.

    A resolved location, a value when one was obtained, and never a value
    without a concrete location.
    """

    @pytest.mark.parametrize('model, data', [
        (Req, {}),
        (Box, {'inner': {}}),
        (Req, {'a': 1, 'z': 2}),
        (Dict[str, int], {'k': 'x'}),
        (Dict[str, int], {1: 'x'}),
        (Dict[str, List[int]], {'k': [1, 'x']}),
        (Dict[str, Dict[str, int]], {'a': {'b': 'x'}}),
        (Tuple[int, str], [1, 2]),
        (Box, {'inner': {'a': 'bad'}}),
        (Dict[str, Union[str, List[int]]], {'v': [1, 'x']}),
        (Union[Dict[str, int], List[int]], {'k': 'x'}),
        (Inventory, {'items': {'apple': {'amount': 'ABC'}}}),
        (int, 'abc'),
        (Set[int], {1, 'x'}),
    ])
    def test_convert(self, model, data):
        obj, detail = convert_with_error_detail(data, model)
        assert obj is NODEFAULT
        assert_invariants(detail)
        assert_json_encodable(detail)
        assert_loc_segments(detail.loc)

    @pytest.mark.parametrize('payload, model', [
        (b'{"a": "bad"}', Req),
        (b'{"a": "bad", "b": "\xff"}', Req),
        (b'{"a": "bad", "b": 1', Req),
        (b'{"a": ', Req),
        ('{"a": "bad"}', Req),
        (b'{"k": "x"}', Dict[str, int]),
        (b'{"k": "x", "b": "\xff"}', Dict[str, int]),
        (b'{"k": "x", "b": 1', Dict[str, int]),
        (b'{"k": "x"} {"j": 1}', Dict[str, int]),
        ('{"a": "bad", "b": "\ud800"}', Req),
    ], ids=[
        'valid', 'bad-tail-byte', 'truncated', 'malformed', 'str-payload',
        'dict-valid', 'dict-bad-tail-byte', 'dict-truncated', 'dict-trailing',
        'str-payload-lone-surrogate',
    ])
    def test_json_payload(self, payload, model):
        obj, detail = load_json_with_error_detail(payload, model)
        assert obj is NODEFAULT
        assert_invariants(detail)
        assert_json_encodable(detail)
        assert_loc_segments(detail.loc)

    @pytest.mark.parametrize('payload, model', [
        (msgspec.msgpack.encode({'a': 'bad'}), Req),
        (b'\x82\xa1a\xa3bad\xa1b\xa1\xff', Req),
        (b'\x82\xa1a\xa3bad', Req),
        (b'\xc1', Req),
        (msgspec.msgpack.encode({'k': 'x'}), Dict[str, int]),
        (b'\x82\xa1k\xa1x\xa1b\xa1\xff', Dict[str, int]),
        (b'\x82\xa1k\xa1x\xa1b', Dict[str, int]),
        (msgspec.msgpack.encode({1: 'x'}), Dict[str, int]),
    ], ids=[
        'valid', 'bad-tail-byte', 'truncated', 'malformed',
        'dict-valid', 'dict-bad-tail-byte', 'dict-truncated', 'dict-key',
    ])
    def test_msgpack_payload(self, payload, model):
        obj, detail = load_msgpack_with_error_detail(payload, model)
        assert obj is NODEFAULT
        assert_invariants(detail)
        assert_json_encodable(detail)
        assert_loc_segments(detail.loc)

    @pytest.mark.parametrize('model, data', [
        (Req, {}),
        (Box, {'inner': {}}),
        (Req, {'a': 1, 'z': 2}),
        (Dict[str, int], {'k': 'x'}),
        (Dict[str, List[int]], {'k': [1, 'x']}),
        (Dict[str, Dict[str, int]], {'a': {'b': 'x'}}),
        (Tuple[int, str], [1, 2]),
        (Union[Dict[str, int], List[int]], {'k': 'x'}),
        (Inventory, {'items': {'apple': {'amount': 'ABC'}}}),
        (int, 'abc'),
        (Set[int], {1, 'x'}),
    ])
    def test_resolve_error(self, model, data):
        """`resolve_error` is the fourth entry that answers with a detail."""
        detail = resolve(model, data)

        assert_json_encodable(detail)
        assert_loc_segments(detail.loc)

    def test_the_two_flags_are_booleans(self):
        """The flags are plain bool fields, not truthy sentinels."""
        detail = resolve(Dict[str, int], {'k': 'x'})
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_the_flags_are_plain_fields(self):
        names = [f.name for f in msgspec.structs.fields(ErrorInfoDetail)]
        assert names == ['msg', 'type', 'loc', 'ctx', 'error_value',
                         'loc_resolved', 'error_value_resolved']


class TestUnresolvable:
    """A corrupted (error, data, model) triple must never raise."""

    @pytest.mark.parametrize('model, data, loc', [
        # placeholders on a model without dict parameters
        (Req, {'a': 1}, ('...',)),
        (Req, {'a': 1}, ('...key',)),
        (dict, {'a': 1}, ('...',)),
        (dict, {'a': 1}, ('...key',)),
        (List[int], [1], ('...',)),
        (int, 1, ('...',)),
        # index on a model that is not a sequence
        (Dict[str, int], {'a': 1}, (0,)),
        (Set[int], {1}, (0,)),
        (List[int], [1], (5,)),
        # field name on a model that is not a struct
        (List[int], [1], ('a',)),
        (int, 1, ('a',)),
        # an array model on object data, and the reverse: the data type decides
        (List[int], {'a': 1}, ('a',)),
        (List[int], {'a': 1, 'b': 2}, ('...',)),
        (List[int], {'0': 1}, ('...',)),
        (Req, [1], ('a',)),
        (Req, {'a': 1}, (0,)),
        # a corrupted loc
        (Req, {}, ('ghost',)),
        (Dict[str, Dict[str, int]], {'a': {'b': 1}}, ('...', 'ghost')),
        (Dict[str, int], {'a': 1}, ('...key', 'ghost')),
        (Req, {}, (None,)),
        (Req, {}, (True,)),
        (Req, {}, (['x'],)),
        (Dict[str, int], {'a': 1}, tuple(['...'] * 64)),
    ])
    def test_no_raise(self, model, data, loc):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=loc)
        detail = resolve_error(error, data, model)
        assert_invariants(detail)
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False
        # The input error is never modified
        assert error.loc == loc

    def test_placeholder_kept_when_unresolvable(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...',))
        detail = resolve_error(error, {'a': 1}, Req)
        assert detail.loc == ('...',)
        assert detail.loc_resolved is False

    def test_literal_tail_is_kept_when_missing(self):
        error = ErrorInfo(msg='m', type=ErrorType.MISSING_FIELD, loc=('a', 'b'))
        detail = resolve_error(error, {}, Req)
        assert detail.loc == ('a', 'b')
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is False


class TestDataTypeMismatch:
    """The data tells how the model was decoded, a mismatch resolves nothing."""

    @pytest.mark.parametrize('model, data, loc', [
        # A dict placeholder needs a dict model with a key and a value type
        (List[int], {'a': 1}, ('...',)),
        (List[int], {'a': 1, 'b': 2}, ('...',)),
        (Tuple[int, ...], {'a': 1}, ('...',)),
        # A field name needs the data to be a dict
        (Req, [1], ('a',)),
        (Req, 'text', ('a',)),
        (Req, 1, ('a',)),
        # A position needs the data to be a list
        (List[int], {'a': 1}, (0,)),
        (List[int], {'0': 1}, (0,)),
        (List[int], 'text', (0,)),
    ])
    def test_nothing_is_resolved(self, model, data, loc):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=loc)

        detail = resolve_error(error, data, model)

        assert detail.loc == loc
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False

    @pytest.mark.parametrize('model, data, loc', [
        (List[int], {'a': 1}, ('...',)),
        (Tuple[int, ...], {'a': 1}, ('...',)),
    ])
    def test_a_kept_placeholder_is_not_a_resolved_location(self, model, data, loc):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=loc)

        detail = resolve_error(error, data, model)

        assert detail.loc_resolved is False

    def test_a_real_location_is_still_resolved(self):
        """The guards reject a mismatch, they do not reject a matching walk."""
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',))
        detail = resolve_error(error, {'a': 'bad'}, Req)
        assert detail.loc == ('a',)
        assert detail.error_value == 'bad'
        assert detail.error_value_resolved is True


class TestFromAttributesObjectGate:
    """`from_attributes` reads the data by attribute only where msgspec does.

    msgspec dispatches on the value before it reads a field: a str, a number, a
    bool, `None`, an array, a set and a buffer are refused at the root with
    ``Expected `object` ``. Such a value can never produce a missing-field error,
    and `getattr` answering ``str.upper`` for the field `upper` is not evidence
    that the message names that field.
    """

    @pytest.mark.parametrize('data', [
        'abc', b'abc', bytearray(b'ab'), memoryview(b'ab'),
        1, 0.5, True, None, [1], (1,), {1}, frozenset({1}),
    ], ids=lambda data: type(data).__name__)
    def test_a_value_msgspec_does_not_read_as_an_object_confirms_nothing(self, data):
        error = parse_msgspec_error('Object missing required field `upper` - at `$`')

        detail = resolve_error(error, data, Doc, from_attributes=True)

        assert detail.loc == ('upper',)
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET
        assert detail.error_value_resolved is False

    def test_a_str_method_is_not_the_missing_field(self):
        """The false positive this gate exists for: `abc.upper` is a method."""
        error = parse_msgspec_error('Object missing required field `upper` - at `$`')

        detail = resolve_error(error, 'abc', Doc, from_attributes=True)

        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    def test_a_source_object_is_still_confirmed(self):
        error = parse_msgspec_error('Object missing required field `upper` - at `$`')

        detail = resolve_error(error, SourceDoc(), Doc, from_attributes=True)

        assert detail.loc == ('upper',)
        assert detail.loc_resolved is True
        assert detail.error_value == 'u'
        assert detail.error_value_resolved is True

    def test_a_range_follows_msgspec(self):
        """
        A `range` is read by attribute, then by subscription, because it holds
        no attribute by a field name. msgspec before 0.23.0 clears the failed
        subscription and reports the field as missing; from 0.23.0 it propagates
        the `TypeError`, so no field error can come from that call.
        """
        error = parse_msgspec_error('Object missing required field `upper` - at `$`')

        detail = resolve_error(error, range(3), Doc, from_attributes=True)

        assert detail.loc == ('upper',)
        assert detail.loc_resolved is (not MSGSPEC_0_23_PLUS)
        assert detail.error_value_resolved is False

    def test_a_nested_value_is_judged_at_its_own_level(self):
        error = parse_msgspec_error('Object missing required field `upper` - at `$.inner`')

        detail = resolve_error(error, {'inner': 'abc'}, DocOuter, from_attributes=True)

        assert detail.loc == ('inner', 'upper')
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    def test_the_same_value_under_an_object_is_confirmed(self):
        error = parse_msgspec_error('Object missing required field `upper` - at `$.inner`')

        detail = resolve_error(error, {'inner': SourceDoc()}, DocOuter, from_attributes=True)

        assert detail.loc == ('inner', 'upper')
        assert detail.loc_resolved is True
        assert detail.error_value == 'u'


class TestModelIsSupported:
    """A model or an option msgspec refuses is a caller bug, not a location."""

    BAD_MODELS = [12345, 'int', object(), ClassVar[int]]

    @pytest.mark.parametrize('model', BAD_MODELS, ids=lambda model: type(model).__name__)
    def test_a_bad_model_raises(self, model):
        error = parse_msgspec_error('Expected `int`, got `str` - at `$.a`')

        with pytest.raises(TypeError, match='is not supported'):
            resolve_error(error, {'a': 'x'}, model)

    def test_a_bad_model_raises_before_a_resolved_detail_is_returned(self):
        error = ErrorInfoDetail(
            msg='m', type=ErrorType.TYPE_MISMATCH, loc=('a',),
            error_value='x', loc_resolved=True, error_value_resolved=True)

        with pytest.raises(TypeError, match='is not supported'):
            resolve_error(error, {'a': 'x'}, ClassVar[int])

    def test_a_bad_option_raises(self):
        error = parse_msgspec_error('Expected `int`, got `str` - at `$.a`')

        with pytest.raises(TypeError, match='dec_hook must be callable'):
            resolve_error(error, {'a': 'x'}, Doc, dec_hook=123)

    def test_a_decoder_is_not_probed(self):
        """A decoder that exists was built from a model msgspec already accepted."""
        error = parse_msgspec_error('Expected `int`, got `str` - at `$.a`')

        detail = resolve_error(error, {'a': 'x'}, msgspec.json.Decoder(Doc))

        assert detail.loc == ('a',)
        assert detail.loc_resolved is True

    def test_data_that_does_not_match_still_answers(self):
        """The new check is about the model, the location rules are unchanged."""
        error = parse_msgspec_error('Expected `int`, got `str` - at `$.a`')

        detail = resolve_error(error, 42, Doc)

        assert detail.loc == ('a',)
        assert detail.loc_resolved is False
        assert detail.error_value is UNSET


class TestResolveErrorOptions:
    """`resolve_error` validates with the options of the failed call."""

    def test_strict_false_finds_the_real_key(self):
        class Inner(Struct):
            a: int

        model = Dict[str, Inner]
        data = {'one': {'a': '1'}, 'two': {'a': 'bad'}}
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...', 'a'))

        detail = resolve_error(error, data, model, strict=False)
        assert_invariants(detail)
        assert detail.loc == ('two', 'a')
        assert detail.error_value == 'bad'

    def test_without_the_option_the_first_key_fails(self):
        class Inner(Struct):
            a: int

        model = Dict[str, Inner]
        data = {'one': {'a': '1'}, 'two': {'a': 'bad'}}
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...', 'a'))

        detail = resolve_error(error, data, model)
        assert detail.loc == ('one', 'a')
        assert detail.error_value == '1'

    def test_str_keys_coerces_the_key(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...key',))
        detail = resolve_error(error, {'1': 5, 'x': 1}, Dict[int, int], str_keys=True)
        assert detail.loc == ('x',)

    def test_a_json_decoder_carries_str_keys(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...key',))
        detail = resolve_error(
            error, {'1': 5, 'x': 1}, msgspec.json.Decoder(Dict[int, int]))
        assert detail.loc == ('x',)

    def test_a_msgpack_decoder_does_not(self):
        error = ErrorInfo(msg='m', type=ErrorType.TYPE_MISMATCH, loc=('...key',))
        detail = resolve_error(
            error, {'1': 5, 'x': 1}, msgspec.msgpack.Decoder(Dict[int, int]))
        assert detail.loc == ('1',)
