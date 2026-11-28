"""Tests for the fixed array-position rules in `parse_position`."""
import sys
from dataclasses import dataclass
from typing import Dict, Generic, List, NamedTuple, NewType, Tuple, TypeVar

import msgspec
import pytest
from msgspec import NODEFAULT, Struct
from typing_extensions import Annotated, Final

from msgspecerror.parse_position import get_position_count, get_struct_position_count, get_tuple_position_count
from msgspecerror.parse_type import origin_args

T = TypeVar('T')


class Row(Struct, array_like=True, forbid_unknown_fields=True):
    x: int
    y: str


class Tagged(Struct, array_like=True, forbid_unknown_fields=True, tag=True):
    x: int
    y: str


class Untagged(Struct, array_like=True, forbid_unknown_fields=True):
    pass


class ObjectRow(Struct, forbid_unknown_fields=True):
    x: int
    y: str


class Box(Struct, Generic[T], array_like=True):
    v: T
    w: str


class Pair(NamedTuple):
    a: int
    b: str


@dataclass
class Point:
    x: int


# A PEP 585 alias is subscriptable only from Python 3.9, and a decorator argument
# is evaluated while this module is imported: collecting the cases behind the
# version guard is what keeps 3.8 from failing the import of the whole suite
# with `TypeError: 'type' object is not subscriptable`.
BUILTIN_TUPLE_ALIASES = []
if sys.version_info >= (3, 9):
    BUILTIN_TUPLE_ALIASES = [
        (tuple[int, str], 2),
        (tuple[()], 0),
        (tuple[int, ...], NODEFAULT),
        (Annotated[tuple[int, str], "meta"], 2),
    ]


class TestGetTuplePositionCount:
    """`get_tuple_position_count` is the one place the fixed-position rule lives.

    `get_default()`, `_get_item_model()` and `get_position_count()` all ask it, so
    the spellings that answer differently from a plain `origin is tuple` check are
    pinned here rather than at each caller.
    """

    @pytest.mark.parametrize("typehint, expected", [
        (Pair, 2),
        (Tuple[int], 1),
        (Tuple[int, str], 2),
        (Tuple[int, Tuple[str], int], 3),
        # Zero positions, not "no fixed length": an empty tuple reads nothing
        (Tuple[()], 0),
        # No fixed number of positions at all
        (tuple, NODEFAULT),
        (Tuple, NODEFAULT),
        (Tuple[int, ...], NODEFAULT),
        (List[int], NODEFAULT),
        (Dict[str, int], NODEFAULT),
        (int, NODEFAULT),
        (Row, NODEFAULT),
        (Point, NODEFAULT),
    ])
    def test_the_count(self, typehint, expected):
        assert get_tuple_position_count(*origin_args(typehint)) == expected

    @pytest.mark.parametrize("typehint", [
        Annotated[Tuple[int, str], "meta"],
        Final[Tuple[int, str]],
        NewType("MyPair", Tuple[int, str]),
    ])
    def test_a_wrapper_does_not_hide_the_count(self, typehint):
        assert get_tuple_position_count(*origin_args(typehint)) == 2

    @pytest.mark.skipif(sys.version_info < (3, 9), reason="PEP 585 aliases need Python 3.9+")
    @pytest.mark.parametrize("typehint, expected", BUILTIN_TUPLE_ALIASES)
    def test_a_builtin_alias(self, typehint, expected):
        """A PEP 585 alias passes `isinstance(..., type)` yet is no tuple subclass."""
        assert get_tuple_position_count(*origin_args(typehint)) == expected


class TestGetStructPositionCount:
    """A tagged struct answers two numbers, everything else none or both alike."""

    def test_an_untagged_array_like_struct(self):
        assert get_struct_position_count(Row) == (2, 2)

    def test_a_tagged_struct_counts_the_tag_apart_from_the_fields(self):
        """msgspec reports the field count as the limit, the array holds one more."""
        assert get_struct_position_count(Tagged) == (2, 3)

    def test_an_empty_array_like_struct(self):
        assert get_struct_position_count(Untagged) == (0, 0)

    def test_an_object_struct_has_no_positions(self):
        assert get_struct_position_count(ObjectRow) is NODEFAULT

    def test_a_type_that_is_no_struct(self):
        for typehint in (int, list, List[int], Pair, Point):
            assert get_struct_position_count(typehint) is NODEFAULT

    def test_a_parametrized_struct_resolves_to_its_origin(self):
        assert get_struct_position_count(Box[int]) == (2, 2)

    def test_an_alias_whose_origin_is_no_class(self):
        """`Annotated[List[int], ...]` forwards no class attribute of its own."""
        assert get_struct_position_count(Annotated[List[int], "meta"]) is NODEFAULT

    def test_unwrap_false_reads_the_model_as_given(self):
        assert get_struct_position_count(Box[int], unwrap=False) is NODEFAULT


class TestGetPositionCount:
    """The dispatch answers for both rules, and only for a model that has positions."""

    @pytest.mark.parametrize("typehint, expected", [
        (Row, (2, 2)),
        (Tagged, (2, 3)),
        (Pair, (2, 2)),
        (Tuple[int, str], (2, 2)),
        (Tuple[()], (0, 0)),
        # No fixed number of positions
        (ObjectRow, NODEFAULT),
        (tuple, NODEFAULT),
        (Tuple[int, ...], NODEFAULT),
        (List[int], NODEFAULT),
        (int, NODEFAULT),
        # A `Meta(max_length=...)` sequence reads its items as values, so the
        # trailing ones are no spare positions
        (Annotated[List[int], msgspec.Meta(max_length=3)], NODEFAULT),
        (Annotated[Dict[str, int], msgspec.Meta(max_length=3)], NODEFAULT),
    ])
    def test_the_positions(self, typehint, expected):
        assert get_position_count(typehint) == expected

    def test_a_wrapper_does_not_hide_the_struct(self):
        assert get_position_count(Annotated[Row, "meta"]) == (2, 2)

    def test_a_known_struct_kind_skips_the_other_rule(self):
        assert get_position_count(Row, known_struct_type='struct') == (2, 2)
        assert get_position_count(ObjectRow, known_struct_type='struct') is NODEFAULT

    def test_a_named_struct_kind_does_not_fall_back(self):
        """Naming 'struct' is the whole answer, so no tuple rule is asked."""
        assert get_position_count(Pair, known_struct_type='struct') is NODEFAULT
        assert get_position_count(Tuple[int, str], known_struct_type='struct') is NODEFAULT

    def test_a_known_namedtuple_kind(self):
        assert get_position_count(Pair, known_struct_type='namedtuple') == (2, 2)

    @pytest.mark.parametrize("known_struct_type", ['dataclass', 'typeddict', 'attrs'])
    def test_an_object_kind_is_answered_without_reading_the_model(self, known_struct_type):
        """None of those kinds can be a tuple, so no tuple rule is asked."""
        assert get_position_count(Pair, known_struct_type=known_struct_type) is NODEFAULT
        assert get_position_count(Tuple[int, str], known_struct_type=known_struct_type) is NODEFAULT
        assert get_position_count(Point, known_struct_type=known_struct_type) is NODEFAULT

    @pytest.mark.parametrize("known_struct_type", ['namedtuple', ''])
    def test_a_tuple_spelling_still_goes_to_the_tuple_rule(self, known_struct_type):
        """`''` is what a plain `Tuple[int, str]` is named, so it is no answer."""
        assert get_position_count(Pair, known_struct_type=known_struct_type) == (2, 2)
        assert get_position_count(Tuple[int, str], known_struct_type=known_struct_type) == (2, 2)
        assert get_position_count(Point, known_struct_type=known_struct_type) is NODEFAULT
        assert get_position_count(int, known_struct_type=known_struct_type) is NODEFAULT
