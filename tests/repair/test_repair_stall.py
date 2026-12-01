"""A repair stops instead of spinning on a location it can not trust.

Two rules end the loop. A round that writes a value passing validation, at a
location an earlier round already wrote and that still fails, can not be about
that value: the path named a healthy entry and the write can never reach the real
error. And a level where the split segment and a declared name the path text
spells are both entries of the data says nothing about which one msgspec wrote,
so nothing is written there at all and the location is reported unconfirmed.

The removal repairs are untouched: every removal reports a different input
position, so neither rule has anything to fire on and the global cap still ends a
long deletion.
"""
from typing import Dict, List

from msgspec import Struct, field
from msgspec.msgpack import encode as msgpack_encode

from msgspecerror import convert_with_default, load_json_with_default, load_msgpack_with_default
from msgspecerror.const import MSG_REPAIR_EXHAUSTED, MSG_REPAIR_STALLED, ErrorType

# --- Test Models ---


class Inner(Struct):
    name: int = 0


class Spin(Struct):
    """`v` is read from the key `inner.name`, which is also a path into `inner`.

    An error at `$.inner.name` can be walked either way: the split makes a path
    into `inner`, while the name `v` reads is one key of the payload. Nothing in
    the text says which one msgspec wrote, so the walk writes nowhere and
    reports the location as one no walk confirmed.
    """

    inner: Inner = field(default_factory=Inner)
    v: int = field(name='inner.name', default=7)


class Ints(Struct):
    items: List[int]


class DictOfInt(Struct):
    m: Dict[str, int] = field(default_factory=dict)


class IntsDefaulted(Struct):
    items: List[int] = field(default_factory=list)


SPIN_DATA = {'inner': {'name': 5}, 'inner.name': 'bad'}
SPIN_JSON = b'{"inner": {"name": 5}, "inner.name": "bad"}'


# --- The loop stops ---


class TestTheLoopStops:
    """One round, no write, one row that claims no location."""

    def test_load_json_stops_before_the_write(self):
        result, errors = load_json_with_default(SPIN_JSON, Spin)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH]
        assert errors[0].loc == ('inner', 'name')
        assert errors[0].loc_resolved is False
        assert errors[0].error_value_resolved is False

    def test_load_msgpack_stops_before_the_write(self):
        result, errors = load_msgpack_with_default(msgpack_encode(SPIN_DATA), Spin)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH]
        assert errors[0].loc_resolved is False

    def test_convert_stops_before_the_write(self):
        data = {'inner': {'name': 5}, 'inner.name': 'bad'}

        result, errors = convert_with_default(data, Spin)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH]
        # Nothing was written, the caller sees its own object untouched
        assert data == SPIN_DATA

    def test_guessing_the_default_does_not_change_the_rounds(self):
        result, errors = load_json_with_default(SPIN_JSON, Spin, guess_default=True)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH]

    def test_no_stall_verdict_is_reported(self):
        """A round that never wrote can not stall on its own write."""
        errors = load_json_with_default(SPIN_JSON, Spin)[1]

        assert MSG_REPAIR_STALLED not in [e.msg for e in errors]
        assert len(errors) == 1


# --- Removals keep running ---


class TestRemovalsAreNotAStall:
    """A removal moves every later item, so its positions never repeat."""

    def test_a_list_of_bad_items_is_still_deleted(self):
        data = b'{"items": [' + b','.join([b'"bad"'] * 5) + b']}'

        result, errors = load_json_with_default(data, Ints)

        assert result == Ints(items=[])
        assert [e.loc for e in errors] == [
            ('items', 0), ('items', 1), ('items', 2), ('items', 3), ('items', 4)]
        assert MSG_REPAIR_STALLED not in [e.msg for e in errors]

    def test_dict_entries_are_still_deleted(self):
        result, errors = load_json_with_default(b'{"m": {"k1": "bad", "k2": "bad"}}', DictOfInt)

        assert result == DictOfInt(m={})
        assert [e.loc for e in errors] == [('m', 'k1'), ('m', 'k2')]
        assert MSG_REPAIR_STALLED not in [e.msg for e in errors]

    def test_the_global_cap_still_ends_a_long_deletion(self):
        data = b'{"items": [' + b','.join([b'"bad"'] * 120) + b']}'

        result, errors = load_json_with_default(data, IntsDefaulted)

        assert result == IntsDefaulted()
        assert errors[-1].type is ErrorType.INPUT_REJECTED
        assert errors[-1].msg == MSG_REPAIR_EXHAUSTED
        assert len(errors) == 101
