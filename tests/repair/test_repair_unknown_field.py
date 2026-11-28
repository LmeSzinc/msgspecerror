"""A key a strict struct does not declare is deleted, the rest of the row is kept.

`forbid_unknown_fields=True` makes msgspec reject a key the model does not
declare with `UNKNOWN_FIELD`. The key is the only thing wrong with the data at
that level, so deleting it is the minimal repair: answering with a default
object instead throws away every other value of the row, and the caller sees a
successful repair and a value that silently lost its data.
"""
from typing import Dict, List, Optional, Union

import pytest
from msgspec import NODEFAULT, Struct
from msgspec.msgpack import encode as msgpack_encode

from msgspecerror import convert_with_default, load_json_with_default, load_msgpack_with_default
from msgspecerror.const import ErrorType
from msgspecerror.parse_error import ErrorInfo
from msgspecerror.repair import _repair_once

# --- Test Models ---


class StrictFlat(Struct, forbid_unknown_fields=True):
    Enable: bool = False
    Count: int = 0


class StrictWithDict(Struct, forbid_unknown_fields=True):
    Enable: bool = False
    Count: int = 0
    Filter: Dict[str, int] = {}


class StrictRequired(Struct, forbid_unknown_fields=True):
    """`needed` has no default, so a row holding an unknown key still fails."""
    needed: int


class StrictInner(Struct, frozen=True, forbid_unknown_fields=True):
    Value: int = 0
    Flag: bool = False


class RowWithStrictNested(Struct):
    Enable: bool = False
    Count: int = 0
    Nested: StrictInner = StrictInner()


class StrictOfStructs(Struct, forbid_unknown_fields=True):
    items: Dict[str, StrictInner] = {}


class StrictOfStructList(Struct, forbid_unknown_fields=True):
    items: List[StrictInner] = []


class TaggedA(Struct, tag='a', forbid_unknown_fields=True):
    x: int = 0


class TaggedB(Struct, tag='b', forbid_unknown_fields=True):
    y: int = 0


class CamelStrict(Struct, rename='camel', forbid_unknown_fields=True):
    my_field: int = 0


def repair(data, model, guess_default=False):
    """Run the msgpack repair family on a plain payload."""
    return load_msgpack_with_default(
        msgpack_encode(data), model, guess_default=guess_default)


def kinds_and_locs(errors):
    """`(type, loc)` of every collected error, the part a caller acts on."""
    return [(error.type, error.loc) for error in errors]


# --- The failing struct is the root model ---


class TestRootUnknownField:
    def test_only_the_unknown_key_is_lost(self):
        result, errors = repair({'Legacy': 1, 'Enable': True, 'Count': 5}, StrictFlat)

        assert result == StrictFlat(Enable=True, Count=5)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]

    def test_the_row_is_written_back_without_the_key(self):
        """The bytes a caller stores are the row without the unknown key."""
        result, _ = repair({'Legacy': 1, 'Enable': True, 'Count': 5}, StrictFlat)

        assert msgpack_encode(result) == msgpack_encode({'Enable': True, 'Count': 5})

    def test_a_value_behind_the_unknown_key_is_repaired(self):
        """msgspec stops at the unknown key, the next round reports the bad value."""
        result, errors = repair({'Legacy': 1, 'Enable': 'yes', 'Count': 5}, StrictFlat)

        assert result == StrictFlat(Enable=False, Count=5)
        assert kinds_and_locs(errors) == [
            (ErrorType.UNKNOWN_FIELD, ('Legacy',)),
            (ErrorType.TYPE_MISMATCH, ('Enable',)),
        ]

    def test_a_value_before_the_unknown_key_is_repaired(self):
        result, errors = repair({'Enable': 'yes', 'Count': 5, 'Legacy': 1}, StrictFlat)

        assert result == StrictFlat(Enable=False, Count=5)
        assert kinds_and_locs(errors) == [
            (ErrorType.TYPE_MISMATCH, ('Enable',)),
            (ErrorType.UNKNOWN_FIELD, ('Legacy',)),
        ]

    def test_a_dict_field_keeps_its_entries(self):
        result, errors = repair(
            {'Legacy': 1, 'Enable': True, 'Count': 5, 'Filter': {'a': 1}},
            StrictWithDict)

        assert result == StrictWithDict(Enable=True, Count=5, Filter={'a': 1})
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]

    def test_every_unknown_key_is_deleted(self):
        result, errors = repair({'Legacy': 1, 'Other': 2, 'Count': 7}, StrictFlat)

        assert result == StrictFlat(Count=7)
        assert kinds_and_locs(errors) == [
            (ErrorType.UNKNOWN_FIELD, ('Legacy',)),
            (ErrorType.UNKNOWN_FIELD, ('Other',)),
        ]

    def test_a_row_that_is_default_anyway_is_unchanged(self):
        """Nothing but the key is lost, the same repair a lenient model gets."""
        result, errors = repair({'Legacy': 1, 'Enable': False, 'Count': 0}, StrictFlat)

        assert result == StrictFlat()
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]

    @pytest.mark.parametrize('guess_default', [False, True], ids=['no-guess', 'guess'])
    def test_a_guessed_default_does_not_bring_the_key_back(self, guess_default):
        result, errors = repair(
            {'Legacy': 1, 'Enable': True, 'Count': 5}, StrictFlat, guess_default=guess_default)

        assert result == StrictFlat(Enable=True, Count=5)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]

    def test_a_renamed_field_is_read_by_its_encode_name(self):
        """The key is deleted as the payload spells it, not as the attribute does."""
        result, errors = repair({'myField': 1, 'extra': 2}, CamelStrict)

        assert result == CamelStrict(my_field=1)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('extra',))]


# --- The failing struct is nested in the model ---


class TestNestedUnknownField:
    def test_the_outer_values_are_kept(self):
        result, errors = repair(
            {'Enable': True, 'Count': 5, 'Nested': {'Value': 1, 'Flag': True, 'Legacy': 9}},
            RowWithStrictNested)

        assert result == RowWithStrictNested(
            Enable=True, Count=5, Nested=StrictInner(Value=1, Flag=True))
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Nested', 'Legacy'))]

    def test_a_dict_entry_keeps_its_siblings(self):
        result, errors = repair(
            {'items': {'a': {'Value': 1, 'Legacy': 9}, 'b': {'Value': 2}}, 'Legacy': 3},
            StrictOfStructs)

        assert result == StrictOfStructs(
            items={'a': StrictInner(Value=1), 'b': StrictInner(Value=2)})
        assert kinds_and_locs(errors) == [
            (ErrorType.UNKNOWN_FIELD, ('items', 'a', 'Legacy')),
            (ErrorType.UNKNOWN_FIELD, ('Legacy',)),
        ]

    def test_a_list_item_is_told_apart_by_its_index(self):
        result, errors = repair(
            {'items': [{'Value': 1}, {'Value': 2, 'Legacy': 9}]}, StrictOfStructList)

        assert result == StrictOfStructList(items=[StrictInner(Value=1), StrictInner(Value=2)])
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('items', 1, 'Legacy'))]


# --- The failing struct is a member of a union ---


class TestUnknownFieldInAUnion:
    def test_a_tagged_member_is_selected_by_its_tag(self):
        result, errors = repair({'type': 'a', 'x': 1, 'zzz': 2}, Union[TaggedA, TaggedB])

        assert result == TaggedA(x=1)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('zzz',))]

    def test_the_tag_wins_over_a_field_of_the_other_member(self):
        """`x` belongs to `TaggedA`, but the tag says the data is a `TaggedB`."""
        result, errors = repair({'type': 'b', 'y': 1, 'x': 2}, Union[TaggedA, TaggedB])

        assert result == TaggedB(y=1)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('x',))]

    def test_a_tagged_member_nested_in_a_container(self):
        result, errors = repair(
            {'k': {'type': 'a', 'x': 1, 'zzz': 2}}, Dict[str, Union[TaggedA, TaggedB]])

        assert result == {'k': TaggedA(x=1)}
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('k', 'zzz'))]

    @pytest.mark.parametrize('model', [Union[StrictFlat, int], Optional[StrictFlat]],
                             ids=['union', 'optional'])
    def test_the_only_struct_member_is_the_failing_one(self, model):
        result, errors = repair({'Legacy': 1, 'Count': 3}, model)

        assert result == StrictFlat(Count=3)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]


# --- The other entry points share the repair engine ---


class TestOtherEntryPoints:
    def test_load_json_with_default(self):
        result, errors = load_json_with_default(
            b'{"Legacy": 1, "Enable": true, "Count": 5}', StrictFlat)

        assert result == StrictFlat(Enable=True, Count=5)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]

    def test_convert_with_default_deletes_from_the_caller_object(self):
        data = {'Legacy': 1, 'Enable': True, 'Count': 5}
        result, errors = convert_with_default(data, StrictFlat)

        assert result == StrictFlat(Enable=True, Count=5)
        assert kinds_and_locs(errors) == [(ErrorType.UNKNOWN_FIELD, ('Legacy',))]
        assert data == {'Enable': True, 'Count': 5}


# --- What the new step must not claim ---


class TestWhatIsNotRepaired:
    def test_a_row_that_is_missing_a_required_value_still_fails(self):
        """Deleting the key does not make an unrepairable row repairable."""
        result, errors = repair({'Legacy': 1}, StrictRequired)

        assert result is NODEFAULT
        assert kinds_and_locs(errors) == [
            (ErrorType.UNKNOWN_FIELD, ('Legacy',)),
            (ErrorType.MISSING_FIELD, ('needed',)),
        ]

    def test_a_loc_that_names_no_key_is_given_up(self):
        """An error and data that don't match must fail, not raise."""
        error = ErrorInfo(msg='fake', type=ErrorType.UNKNOWN_FIELD, loc=('ghost',))

        result, reported = _repair_once({'Enable': True}, StrictFlat, error)

        assert result is NODEFAULT
        assert isinstance(reported, ErrorInfo)

    def test_a_union_the_data_does_not_select_is_given_up(self):
        """No tag field in the data, so the member an unknown key failed is unknown."""
        error = ErrorInfo(msg='fake', type=ErrorType.UNKNOWN_FIELD, loc=('zzz',))

        result, reported = _repair_once({'x': 1}, Union[TaggedA, TaggedB], error)

        assert result is NODEFAULT
        assert isinstance(reported, ErrorInfo)


class TestFailedRepairPutsTheKeyBack:
    """The deletion is journaled like every other write of the repair."""

    def test_a_deleted_unknown_key_comes_back(self):
        data = {'Legacy': 1, 'needed': 'bad'}
        result, errors = convert_with_default(data, StrictRequired)

        assert result is NODEFAULT
        assert kinds_and_locs(errors) == [
            (ErrorType.UNKNOWN_FIELD, ('Legacy',)),
            (ErrorType.TYPE_MISMATCH, ('needed',)),
        ]
        assert data == {'Legacy': 1, 'needed': 'bad'}
