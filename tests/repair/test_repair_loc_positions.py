"""Positions in a repair report name the input, not the data being repaired.

A repair removes one item per round, and every removal moves the items behind
it. The error a later round reports is the one msgspec raised against the data
as the earlier rounds left it, so handing its location back as it is names the
wrong item: repairing `["bad", "bad", "bad"]` reported `('items', 0)` three
times. The journal of what a repair removed turns such a position back into the
position the payload had, which is where a caller looks it up.

What must not change is everything a removal can not move: a mapping key, a
position the repair never deletes from (an `array_like` struct whose tail is
cut), and a `*_with_error` family, which never writes to the data at all.
"""
from typing import Dict, List

import msgspec.msgpack
from msgspec import Struct

from msgspecerror import convert_with_default, load_json_with_default, load_msgpack_with_default


class Items(Struct):
    items: List[int]


class TwoLists(Struct):
    a: List[int]
    b: List[int]


class Rows(Struct):
    rows: List[List[int]]


class Item(Struct):
    """Two required fields, so a missing one drops the item that holds it."""
    v: int
    w: int


class Nest(Struct):
    xs: List[Item]


class Row(Struct, array_like=True, forbid_unknown_fields=True):
    """A model whose positions are fixed, so a long array is cut at the tail."""
    a: int
    b: int


class Holds(Struct):
    rows: List[Row]


class Cells(Struct):
    xs: List[Dict[str, int]]


class Named(Struct):
    name: int


class Aliased(Struct):
    inner: Named
    marker: int = 0


class TestRemovedItems:
    """An item the repair deleted must be reported where the payload had it."""

    def test_every_removed_item_keeps_its_own_position(self):
        result, errors = load_json_with_default(b'{"items": ["a", "b", "c"]}', Items)

        assert [e.loc for e in errors] == [('items', 0), ('items', 1), ('items', 2)]
        assert all(e.loc_resolved for e in errors)
        assert result.items == []

    def test_a_valid_item_between_two_removed_ones(self):
        result, errors = load_json_with_default(b'{"items": [1, "x", 3, "y"]}', Items)

        assert [e.loc for e in errors] == [('items', 1), ('items', 3)]
        assert result.items == [1, 3]

    def test_a_replaced_item_keeps_its_position(self):
        """Nothing is removed, so the positions are the ones msgspec reported."""
        result, errors = load_json_with_default(
            b'{"items": ["a", "b", "c"]}', Items, guess_default=True)

        assert [e.loc for e in errors] == [('items', 0), ('items', 1), ('items', 2)]
        assert result.items == [0, 0, 0]

    def test_the_caller_object_reports_the_same_positions(self):
        data = {'items': ['a', 'b', 'c']}

        result, errors = convert_with_default(data, Items)

        assert [e.loc for e in errors] == [('items', 0), ('items', 1), ('items', 2)]
        assert result.items == []

    def test_the_two_entries_of_the_family_agree(self):
        payload = b'{"items": ["a", "b", "c"]}'

        loaded, load_errors = load_json_with_default(payload, Items)
        converted, convert_errors = convert_with_default({'items': ['a', 'b', 'c']}, Items)

        assert [e.loc for e in load_errors] == [e.loc for e in convert_errors]
        assert loaded.items == converted.items

    def test_a_sequence_subclass_is_translated_too(self):
        """`convert` takes a `list` subclass, and the engine removes its items."""

        class BadList(list):
            pass

        result, errors = convert_with_default({'items': BadList(['a', 'b', 3])}, Items)

        assert [e.loc for e in errors] == [('items', 0), ('items', 1)]
        assert result.items == [3]

    def test_a_failed_repair_restores_the_object_it_describes(self):
        """The locations still name the input, and the input is put back."""

        class Required(Struct):
            items: List[int]
            needed: int

        data = {'items': ['a', 'b'], 'needed': 'bad'}

        result, errors = convert_with_default(data, Required)

        assert [e.loc for e in errors] == [('items', 0), ('items', 1), ('needed',)]
        assert data == {'items': ['a', 'b'], 'needed': 'bad'}


class TestNestedPositions:
    """A removal moves items in the sequence it happened in, and no other."""

    def test_two_sequences_keep_their_own_positions(self):
        result, errors = load_json_with_default(b'{"a": ["x", 1, "y"], "b": ["z", 2]}', TwoLists)

        assert [e.loc for e in errors] == [('a', 0), ('a', 2), ('b', 0)]
        assert (result.a, result.b) == ([1], [2])

    def test_a_sequence_of_sequences(self):
        result, errors = load_json_with_default(b'{"rows": [["a", 1, "b"], ["c", 2]]}', Rows)

        assert [e.loc for e in errors] == [('rows', 0, 0), ('rows', 0, 2), ('rows', 1, 0)]
        assert result.rows == [[1], [2]]

    def test_an_item_dropped_for_a_missing_field_moves_the_ones_behind_it(self):
        """`xs[1]` is dropped whole, so the item it hid is reported as `xs[2]`."""
        result, errors = load_json_with_default(
            b'{"xs": [{"v": 1, "w": 1}, {"v": 2}, {"v": "bad", "w": 3}]}', Nest)

        assert [e.loc for e in errors] == [('xs', 1, 'w'), ('xs', 2, 'v')]
        assert [(item.v, item.w) for item in result.xs] == [(1, 1)]

    def test_a_deeper_removal_does_not_move_the_outer_positions(self):
        """The row index is untouched, and the item behind a removal moves."""
        result, errors = load_json_with_default(b'{"rows": [["a", 1], ["b", 2, 3, "c"]]}', Rows)

        assert [e.loc for e in errors] == [('rows', 0, 0), ('rows', 1, 0), ('rows', 1, 3)]
        assert result.rows == [[1], [2, 3]]


class TestThroughAPlaceholder:
    """A dict error is reported at `...` until the walk names the key.

    That placeholder is exactly where a translation walk has to stop, so the
    positions below it are translated once the walk has resolved the key.
    """

    def test_a_list_inside_an_unnamed_dict_entry(self):
        class ByKey(Struct):
            m: Dict[str, List[int]]

        result, errors = load_json_with_default(b'{"m": {"k1": ["a", "b", "c"]}}', ByKey)

        assert [e.loc for e in errors] == [('m', 'k1', 0), ('m', 'k1', 1), ('m', 'k1', 2)]
        assert result.m == {'k1': []}

    def test_two_dict_entries_keep_their_own_positions(self):
        class ByKey(Struct):
            m: Dict[str, List[int]]

        result, errors = load_json_with_default(
            b'{"m": {"k1": ["a", "b"], "k2": ["c", "d"]}}', ByKey)

        assert [e.loc for e in errors] == [
            ('m', 'k1', 0), ('m', 'k1', 1), ('m', 'k2', 0), ('m', 'k2', 1)]
        assert result.m == {'k1': [], 'k2': []}

    def test_a_valid_item_in_front_of_the_removed_ones(self):
        class ByKey(Struct):
            m: Dict[str, List[int]]

        result, errors = load_json_with_default(b'{"m": {"k1": [1, "a", "b"]}}', ByKey)

        assert [e.loc for e in errors] == [('m', 'k1', 1), ('m', 'k1', 2)]
        assert result.m == {'k1': [1]}


class TestPositionsThatDoNotMove:
    """A removal in one place must not move a position somewhere else."""

    def test_mapping_keys_are_not_positions(self):
        class M(Struct):
            m: Dict[str, int]

        result, errors = load_json_with_default(b'{"m": {"k1": "a", "k2": "b"}}', M)

        assert [e.loc for e in errors] == [('m', 'k1'), ('m', 'k2')]

    def test_a_cut_tail_moves_nothing(self):
        """The repair only deletes past the positions the model reads."""
        payload = msgspec.msgpack.encode({'rows': [[1, 2, 3], [4, 5, 6]]})

        result, errors = load_msgpack_with_default(payload, Holds)

        assert [e.loc for e in errors] == [('rows', 0), ('rows', 1)]
        assert [(row.a, row.b) for row in result.rows] == [(1, 2), (4, 5)]

    def test_a_mapping_inside_a_sequence(self):
        result, errors = load_json_with_default(b'{"xs": [{"a": "x"}, {"b": "y"}]}', Cells)

        assert [e.loc for e in errors] == [('xs', 0, 'a'), ('xs', 1, 'b')]

    def test_the_with_error_family_reports_the_input_untouched(self):
        """Nothing is written there, so there is nothing to translate."""
        from msgspecerror import load_json_with_error

        result, error = load_json_with_error(b'{"items": ["a", "b"]}', Items)

        assert result is msgspec.NODEFAULT
        assert error.loc == ('items', 0)
