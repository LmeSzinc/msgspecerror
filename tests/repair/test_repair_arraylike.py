"""A model that declares a fixed number of array positions deletes the items past them.

`forbid_unknown_fields=True` on an `array_like` struct turns a trailing item into
a validation error, the positional counterpart of an unknown key, and a NamedTuple
and a fixed-size tuple reject one the same way. The item has no field to be read
into, so deleting it is the minimal repair and the only one that keeps the values
the fields do read. The limit is taken from `ctx.max_length`, which is the count
msgspec compared against, so no model is resolved a second time just to count
positions.
"""
import sys
from typing import Dict, Final, List, NamedTuple, NewType, Optional, Tuple, Union

import pytest
from msgspec import NODEFAULT, Meta, Struct
from msgspec.msgpack import encode as msgpack_encode
from typing_extensions import Annotated

from msgspecerror import convert_with_default, load_json_with_default, load_msgpack_with_default
from msgspecerror.const import ErrorType
from msgspecerror.parse_ctx import ErrorCtx
from msgspecerror.parse_error import ErrorInfo
from msgspecerror.repair import _trim_extra_items

# --- Test Models ---


class Row(Struct, array_like=True, forbid_unknown_fields=True, frozen=True):
    x: int = 0
    y: str = ''


class TaggedRow(Struct, tag=True, array_like=True, forbid_unknown_fields=True, frozen=True):
    """The tag is encoded as the first item, outside the counted fields."""

    x: int = 0
    y: str = ''


class LooseRow(Struct, array_like=True, frozen=True):
    """No `forbid_unknown_fields`: msgspec ignores the trailing items itself."""

    x: int = 0
    y: str = ''


class Inner(Struct, array_like=True, forbid_unknown_fields=True, frozen=True):
    a: int = 0


class Outer(Struct, array_like=True, forbid_unknown_fields=True, frozen=True):
    """An `array_like` struct holding another one."""

    inner: Inner = Inner()
    b: int = 0


class Holder(Struct):
    row: Row = Row()
    tag: str = 't'


class TaggedHolder(Struct):
    row: TaggedRow = TaggedRow()
    tag: str = 't'


class AnnotatedHolder(Struct):
    row: Annotated[Row, Meta()] = Row()


class CappedHolder(Struct):
    """The same error from a `Meta` constraint, which must not be trimmed."""

    items: Annotated[List[int], Meta(max_length=2)] = []


class Pair(NamedTuple):
    a: int
    b: str


class PairHolder(Struct):
    pair: Pair = Pair(0, '')


class TupleHolder(Struct):
    pair: Tuple[int, str] = (0, '')


# Every spelling that reaches the same fixed-length tuple by a different route.
# They matter because each one hides the type arguments from a different check:
# `Annotated`, `NewType` and `Final` from an attribute read, and a PEP 585 alias
# from `isinstance`/`issubclass` (it passes `isinstance(..., type)` yet answers
# False for `issubclass(tuple[int, str], tuple)`). A PEP 585 alias is only
# subscriptable from Python 3.9, so those spellings are collected there.
TUPLE_SPELLINGS = [
    ('typing', Tuple[int, str]),
    ('annotated', Annotated[Tuple[int, str], Meta(description='a wrapped fixed tuple')]),
    ('newtype', NewType('AliasedTuple', Tuple[int, str])),
    ('final', Final[Tuple[int, str]]),
    ('annotated-final', Annotated[Final[Tuple[int, str]], Meta(description='nested wrappers')]),
]
EMPTY_TUPLE_SPELLINGS = [('typing', Tuple[()])]
if sys.version_info >= (3, 9):
    TUPLE_SPELLINGS += [
        ('builtin', tuple[int, str]),
        ('annotated-builtin', Annotated[tuple[int, str], Meta(description='wrapped builtin')]),
        ('newtype-builtin', NewType('AliasedBuiltinTuple', tuple[int, str])),
        ('final-builtin', Final[tuple[int, str]]),
    ]
    EMPTY_TUPLE_SPELLINGS += [('builtin', tuple[()])]


def _tuple_holder(model):
    """Build a struct holding the spelling in one field, so it is reached by name."""
    return type('Holder', (Struct,), {'__annotations__': {'v': model}})


class NeedsAValueLast(Struct, kw_only=True):
    """`needed` fails after the row has already been trimmed."""

    row: Row = Row()
    needed: int


def repair(data, model, guess_default=False):
    """Run the msgpack repair family on a plain payload."""
    return load_msgpack_with_default(
        msgpack_encode(data), model, guess_default=guess_default)


def length_error(max_length=None, min_length=None):
    """Build the error msgspec raises for an array of the wrong length.

    Args:
        max_length (int): The upper bound the error carries. Defaults to None,
            which is what a hand built error without a parsed context holds
        min_length (int): The lower bound the error carries. msgspec sets it for
            an exact length (`Expected `array` of length N`) and leaves it None
            for a ceiling alone (`at most length N`)

    Returns:
        ErrorInfo: The error, located at the root
    """
    return ErrorInfo(
        msg='fake', type=ErrorType.ARRAY_LENGTH_CONSTRAINT, loc=(),
        ctx=ErrorCtx(min_length=min_length, max_length=max_length))


def kinds_and_locs(errors):
    """`(type, loc)` of every collected error, the part a caller acts on."""
    return [(error.type, error.loc) for error in errors]


# --- The failing array is the root model ---


class TestRootArray:
    def test_the_items_past_the_fields_are_deleted(self):
        result, errors = repair([1, 'a', 'zzz'], Row)

        assert result == Row(x=1, y='a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_every_extra_item_is_deleted_at_once(self):
        """The limit comes from the error, so the count does not matter."""
        result, errors = repair([1, 'a', 'z1', 'z2', 'z3'], Row)

        assert result == Row(x=1, y='a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_the_tag_is_not_one_of_the_points(self):
        """msgspec counts fields only, the tag sits outside that count."""
        result, errors = repair(['TaggedRow', 1, 'a', 'zzz'], TaggedRow)

        assert result == TaggedRow(x=1, y='a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_a_short_array_is_left_to_msgspec(self):
        """A missing item is not a trailing one, msgspec applies the field default."""
        result, errors = repair([1], Row)

        assert result == Row(x=1, y='')
        assert errors == []

    def test_a_loose_array_like_struct_never_reaches_the_repair(self):
        """Without `forbid_unknown_fields` msgspec ignores the trailing items."""
        result, errors = repair([1, 'a', 'zzz'], LooseRow)

        assert result == LooseRow(x=1, y='a')
        assert errors == []

    def test_a_plain_list_with_a_cap_is_not_trimmed(self):
        """Its items past the cap are values the model reads, not spare positions."""
        result, errors = convert_with_default({'items': [1, 2, 3]}, CappedHolder)

        assert result == CappedHolder(items=[])
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('items',))]

    @pytest.mark.parametrize('model', [Tuple[int, str], Pair], ids=['tuple', 'namedtuple'])
    def test_another_positional_model_is_trimmed_too(self, model):
        """A NamedTuple and a fixed-size tuple declare their positions as well."""
        assert _trim_extra_items([1, 'a', 'zzz'], model, length_error(2, min_length=2)) is True
        # The data itself is a tuple here, and a repair can not write into one
        assert _trim_extra_items((1, 'a', 'zzz'), model, length_error(2, min_length=2)) is False


# --- The other models that declare a fixed number of positions ---


class TestFixedLengthModels:
    """A NamedTuple and a fixed-size tuple reject a trailing item as well.

    Both decode from an array of a fixed length, so an item past the last field
    belongs to no position. msgspec reports that length as an exact one, which
    sets both bounds of the error, and the bound is what tells them apart from a
    `Meta(max_length=...)` sequence whose items the model all reads.
    """

    def test_a_named_tuple_at_the_root(self):
        result, errors = repair([1, 'a', 'zzz'], Pair)

        assert result == Pair(a=1, b='a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_a_fixed_size_tuple_at_the_root(self):
        result, errors = repair([1, 'a', 'zzz'], Tuple[int, str])

        assert result == (1, 'a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_a_named_tuple_field(self):
        result, errors = repair({'pair': [1, 'a', 'zzz']}, PairHolder)

        assert result == PairHolder(pair=Pair(a=1, b='a'))
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('pair',))]

    def test_a_fixed_size_tuple_field(self):
        result, errors = repair({'pair': [1, 'a', 'zzz']}, TupleHolder)

        assert result == TupleHolder(pair=(1, 'a'))
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('pair',))]

    def test_a_json_named_tuple_field_is_reachable(self):
        """The exact-length message keeps its path, so json repairs it too.

        Only the `at most length` message of an `array_like` struct loses the
        path on json, an exact length is reported with `- at <path>` by every
        codec.
        """
        result, errors = load_json_with_default(b'{"pair": [1, "a", "zzz"]}', PairHolder)

        assert result == PairHolder(pair=Pair(a=1, b='a'))
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('pair',))]

    def test_a_short_named_tuple_is_left_alone(self):
        """A missing item is not a trailing one, and there is nothing to delete."""
        result, errors = repair([1], Pair)

        assert result is NODEFAULT
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    @pytest.mark.parametrize('model', [model for _, model in EMPTY_TUPLE_SPELLINGS],
                             ids=[spelling for spelling, _ in EMPTY_TUPLE_SPELLINGS])
    def test_an_empty_fixed_size_tuple_deletes_every_item(self, model):
        """Both spellings declare zero positions, and msgspec counts zero.

        `Tuple[()]` writes the argument as `((),)` and `tuple[()]` as `()`, so the
        count has to read both as zero. A default construct of the model returns `()`
        as well, which is why the deletion is asserted on the data itself.
        """
        value = [1]

        assert _trim_extra_items(value, model, length_error(0, min_length=0)) is True
        assert value == []

    @pytest.mark.parametrize('model', [Tuple[int, ...], tuple], ids=['variadic', 'bare'])
    def test_a_tuple_without_a_fixed_length_is_not_trimmed(self, model):
        """It accepts any number of items, so none of them is beyond its positions."""
        assert _trim_extra_items([1, 2, 3], model, length_error(2, min_length=2)) is False

    @pytest.mark.parametrize('model', [model for _, model in TUPLE_SPELLINGS],
                             ids=[spelling for spelling, _ in TUPLE_SPELLINGS])
    def test_a_wrapped_fixed_size_tuple_is_trimmed_too(self, model):
        """A wrapper hides the type arguments, and they still name the positions."""
        holder = _tuple_holder(model)
        result, errors = repair({'v': [1, 'a', 'zzz']}, holder)

        assert result == holder(v=(1, 'a'))
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('v',))]

    @pytest.mark.parametrize('model', [model for _, model in TUPLE_SPELLINGS],
                             ids=[spelling for spelling, _ in TUPLE_SPELLINGS])
    def test_a_wrapped_fixed_size_tuple_at_the_root(self, model):
        """The root call site gets the typehint as declared, so it wraps as well."""
        result, errors = repair([1, 'a', 'zzz'], model)

        assert result == (1, 'a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]


# --- The failing array is nested in the model ---


class TestNestedArray:
    def test_a_field_keeps_its_siblings(self):
        result, errors = repair({'row': [1, 'a', 'zzz'], 'tag': 'k'}, Holder)

        assert result == Holder(row=Row(x=1, y='a'), tag='k')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('row',))]

    def test_a_tagged_field_keeps_its_last_value(self):
        result, errors = repair({'row': ['TaggedRow', 1, 'a', 'zzz'], 'tag': 'k'}, TaggedHolder)

        assert result == TaggedHolder(row=TaggedRow(x=1, y='a'), tag='k')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('row',))]

    def test_an_annotated_field_is_trimmed_too(self):
        result, errors = repair({'row': [1, 'a', 'zzz']}, AnnotatedHolder)

        assert result == AnnotatedHolder(row=Row(x=1, y='a'))
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('row',))]

    def test_a_dict_value_keeps_its_key(self):
        result, errors = repair({'k': [1, 'a', 'zzz']}, Dict[str, Row])

        assert result == {'k': Row(x=1, y='a')}
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ('k',))]

    def test_a_list_item_keeps_its_position(self):
        result, errors = repair([[1, 'a', 'zzz']], List[Row])

        assert result == [Row(x=1, y='a')]
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, (0,))]

    def test_a_position_of_an_array_like_struct(self):
        """The index is a field of the outer array, and holds the failing array."""
        result, errors = repair([[1, 'z'], 2], Outer)

        assert result == Outer(inner=Inner(a=1), b=2)
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, (0,))]

    def test_both_levels_are_trimmed(self):
        result, errors = repair([[1, 'z'], 2, 3], Outer)

        assert result == Outer(inner=Inner(a=1), b=2)
        assert kinds_and_locs(errors) == [
            (ErrorType.ARRAY_LENGTH_CONSTRAINT, (0,)),
            (ErrorType.ARRAY_LENGTH_CONSTRAINT, ()),
        ]

    def test_a_bad_value_is_repaired_after_the_trim(self):
        """Deleting the tail does not stop the walk from fixing what is left."""
        result, errors = repair([1, 5, 'zzz'], Row)

        assert result == Row(x=1, y='')
        assert kinds_and_locs(errors) == [
            (ErrorType.TYPE_MISMATCH, (1,)),
            (ErrorType.ARRAY_LENGTH_CONSTRAINT, ()),
        ]

    def test_a_bad_sibling_is_repaired_after_the_trim(self):
        result, errors = repair({'row': [1, 'a', 'zzz'], 'tag': 5}, Holder)

        assert result == Holder(row=Row(x=1, y='a'), tag='t')
        assert kinds_and_locs(errors) == [
            (ErrorType.ARRAY_LENGTH_CONSTRAINT, ('row',)),
            (ErrorType.TYPE_MISMATCH, ('tag',)),
        ]


# --- The other entry points share the repair engine ---


class TestOtherEntryPoints:
    def test_load_json_with_default_at_the_root(self):
        result, errors = load_json_with_default(b'[1, "a", "zzz"]', Row)

        assert result == Row(x=1, y='a')
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_load_json_with_default_can_not_locate_a_nested_array(self):
        """msgspec's json decoder raises this error without a path.

        Its streaming parser does not know the remaining size, so the message is
        `Expected `array` of at most length 2`: no `got`, and no `- at <path>`
        either. The repair therefore has no location to trim, and the row falls
        back to its default. This pins the behaviour so an upstream fix shows up
        here as a failure rather than as a silent change.
        """
        result, errors = load_json_with_default(b'{"row": [1, "a", "zzz"]}', Holder)

        assert result == Holder(row=Row(x=0, y=''))
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_convert_with_default_trims_the_caller_list(self):
        inner = [1, 'a', 'zzz']
        data = {'row': inner}
        result, errors = convert_with_default(data, Holder)

        assert result == Holder(row=Row(x=1, y='a'))
        assert data['row'] is inner
        assert inner == [1, 'a']


# --- What the trim must not do ---


class TestGuard:
    def test_an_error_that_is_not_a_length_one_is_ignored(self):
        error = ErrorInfo(msg='fake', type=ErrorType.TYPE_MISMATCH, loc=())

        assert _trim_extra_items([1, 'a', 'zzz'], Row, error) is False

    def test_a_length_error_without_a_limit_is_ignored(self):
        """A hand built error may carry no parsed context."""
        assert _trim_extra_items([1, 'a', 'zzz'], Row, length_error()) is False

    def test_a_value_that_can_not_be_written_is_ignored(self):
        assert _trim_extra_items((1, 'a', 'zzz'), Row, length_error(2)) is False
        assert _trim_extra_items('zzz', Row, length_error(2)) is False

    def test_a_value_that_fits_is_ignored(self):
        assert _trim_extra_items([1, 'a'], Row, length_error(2)) is False

    def test_a_limit_from_another_model_is_ignored(self):
        """A nested array reports its own field count, not this model's.

        The item past this model's field count is not spare then, it is a sibling
        field the outer array really holds. Trimming would drop it.
        """
        assert Row.__struct_fields__ == ('x', 'y')
        assert _trim_extra_items([1, 'a', 'zzz'], Row, length_error(1)) is False
        assert _trim_extra_items([1, 'a', 'zzz'], Row, length_error(3)) is False

    def test_a_model_that_is_not_an_array_like_struct_is_ignored(self):
        class Plain(Struct):
            a: int = 0
            b: int = 0

        error = length_error(2)
        assert _trim_extra_items([1, 2, 3], Plain, error) is False
        assert _trim_extra_items([1, 2, 3], List[int], error) is False
        assert _trim_extra_items([1, 2, 3], Dict[str, int], error) is False

    def test_a_union_root_is_not_trimmed(self):
        """The array member of a union is not named without resolving the union."""
        result, errors = repair([1, 'a', 'zzz'], Union[Row, int])

        assert result is NODEFAULT
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_an_optional_root_is_not_trimmed(self):
        result, errors = repair([1, 'a', 'zzz'], Optional[Row])

        assert result is None
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_a_nested_array_of_an_array_like_root_is_not_trimmed(self):
        """The lost path must not be read as "the root array is too long".

        The root holds its own field count, so the limit in the error belongs to
        the nested array and the root is left alone. Only the codec that keeps the
        path can repair this shape.
        """
        result, errors = load_json_with_default(b'[[1, "z"], 2]', Outer)

        assert result is NODEFAULT
        assert kinds_and_locs(errors) == [(ErrorType.ARRAY_LENGTH_CONSTRAINT, ())]

    def test_the_same_shape_is_repaired_when_the_codec_keeps_the_path(self):
        result, errors = repair([[1, 'z'], 2], Outer)

        assert result == Outer(inner=Inner(a=1), b=2)
        assert kinds_and_locs(errors) == [
            (ErrorType.ARRAY_LENGTH_CONSTRAINT, (0,)),
        ]


class TestUndo:
    """The deletion is journaled like every other write of the repair."""

    def test_a_trimmed_array_comes_back(self):
        data = {'row': [1, 'a', 'zzz'], 'needed': 'bad'}
        result, errors = convert_with_default(data, NeedsAValueLast)

        assert result is NODEFAULT
        assert kinds_and_locs(errors) == [
            (ErrorType.ARRAY_LENGTH_CONSTRAINT, ('row',)),
            (ErrorType.TYPE_MISMATCH, ('needed',)),
        ]
        assert data == {'row': [1, 'a', 'zzz'], 'needed': 'bad'}
