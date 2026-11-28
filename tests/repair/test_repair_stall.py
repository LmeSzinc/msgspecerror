"""A repair that writes the same place twice stops the loop instead of spinning.

A repair writes a value that passed validation, and the location names the
caller's data, not the data as the earlier rounds left it. Either property alone
makes a repeat conclusive: the same error at the same location one round later
can not be about the value, so the path named a healthy entry and the write can
never reach the real error. The loop stops there and says why.

The removal repairs are untouched: every removal reports a different input
position, so the rule has nothing to fire on and the global cap still ends a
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

    An error at `$.inner.name` can be walked either way. The walk takes it as a
    path and writes the default into `inner.name`, while the value `v` reads is
    still `"bad"`: the same error at the same location comes back every round.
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
    """One write, one repeat, one verdict."""

    def test_load_json_stops_after_the_repeated_round(self):
        result, errors = load_json_with_default(SPIN_JSON, Spin)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH, ErrorType.INPUT_REJECTED]

    def test_load_msgpack_stops_after_the_repeated_round(self):
        result, errors = load_msgpack_with_default(msgpack_encode(SPIN_DATA), Spin)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH, ErrorType.INPUT_REJECTED]

    def test_convert_stops_after_the_repeated_round(self):
        data = {'inner': {'name': 5}, 'inner.name': 'bad'}

        result, errors = convert_with_default(data, Spin)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH, ErrorType.INPUT_REJECTED]
        # The write the first round made is put back, the caller sees its object
        assert data == SPIN_DATA

    def test_guessing_the_default_does_not_change_the_rounds(self):
        result, errors = load_json_with_default(SPIN_JSON, Spin, guess_default=True)

        assert result == Spin()
        assert [e.type for e in errors] == [ErrorType.TYPE_MISMATCH, ErrorType.INPUT_REJECTED]

    def test_the_verdict_names_a_repeated_location(self):
        errors = load_json_with_default(SPIN_JSON, Spin)[1]

        verdict = errors[-1]
        assert verdict.msg == MSG_REPAIR_STALLED
        assert verdict.type is ErrorType.INPUT_REJECTED
        # Nothing points at a value: the walk wrote a healthy one and it stayed
        assert verdict.loc == ()

    def test_the_location_is_reported_once(self):
        """The second round says nothing the first one did not, so it adds no row."""
        errors = load_json_with_default(SPIN_JSON, Spin)[1]

        located = [e for e in errors if e.type is not ErrorType.INPUT_REJECTED]
        assert [e.loc for e in located] == [('inner', 'name')]

    def test_the_loop_writes_once(self):
        """The write is not repeated up to ``MAXIMUM_REPAIR`` times."""
        errors = load_json_with_default(SPIN_JSON, Spin)[1]

        assert len(errors) == 2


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
