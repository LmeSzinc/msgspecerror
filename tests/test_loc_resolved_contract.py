"""The two `loc_resolved` claims, in both directions.

The flag answers one question: did a walk confirm this location as the place the
error is, or is it only the path the message spelled? It is not a test for a
placeholder in `loc`:

- a dict key that really is named `...` walks through fine and reports True,
- a location that holds no placeholder at all reports False when no walk reached
  it, e.g. a payload that can not be decoded twice.
"""
from typing import Dict, Set

import pytest
from msgspec import Struct, field

from msgspecerror import (
    ErrorInfoDetail, convert_with_default, convert_with_error_detail, load_json_with_default,
    load_json_with_error_detail
)
from msgspecerror.parse_error import _has_placeholder

# --- Test Models ---


class DictOfInt(Struct):
    m: Dict[str, int] = field(default_factory=dict)


class MissingDots(Struct):
    x: int = field(name='...')


class UnknownDots(Struct, forbid_unknown_fields=True):
    keep: str = ''


class Inner(Struct):
    name: int = 0


class Nested(Struct):
    inner: Inner = field(default_factory=Inner)


class Req(Struct):
    a: int


class InnerAlias(Struct):
    """`v` is read from the single key `inner.name`, `inner` is a field of its own."""

    inner: Inner = field(default_factory=Inner)
    v: int = field(name='inner.name', default=7)


# --- True, placeholder text included ---


class TestATrueLocationCanHoldThePlaceholderText:
    """A key named `...` is a real key, and the walk resolves it."""

    def test_a_dict_key_named_like_the_placeholder(self):
        detail = load_json_with_error_detail(b'{"m": {"...": "bad"}}', DictOfInt)[1]

        assert isinstance(detail, ErrorInfoDetail)
        assert detail.loc == ('m', '...')
        assert detail.error_value == 'bad'
        # The text is the placeholder text, and the location is still resolved
        assert _has_placeholder(detail.loc)
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_a_missing_field_named_like_the_placeholder(self):
        detail = load_json_with_error_detail(b'{}', MissingDots)[1]

        assert detail.loc == ('...',)
        assert _has_placeholder(detail.loc)
        # A missing field is reported by where it should have been, and the
        # struct declares the name: the location is the one the message names
        assert detail.loc_resolved is True

    def test_an_unknown_field_named_like_the_placeholder(self):
        detail = load_json_with_error_detail(b'{"...": 1}', UnknownDots)[1]

        assert detail.loc == ('...',)
        assert _has_placeholder(detail.loc)
        assert detail.loc_resolved is True

    def test_a_key_named_like_the_placeholder_in_the_repair_family(self):
        _, errors = load_json_with_default(b'{"m": {"...": "bad"}}', DictOfInt)

        assert [e.loc for e in errors] == [('m', '...')]
        assert errors[0].loc_resolved is True


# --- False, no placeholder anywhere ---


class TestAFalseLocationCanHoldNoPlaceholder:
    """Nothing was walked, so the location is only what the message spelled."""

    @pytest.mark.parametrize('payload', [
        # The payload does not decode twice, so there is nothing to walk
        b'{"a": "bad", "b": 1',
        # The typed decode itself failed before it read a value
        b'{"a": ',
    ])
    def test_a_payload_that_can_not_be_walked(self, payload):
        detail = load_json_with_error_detail(payload, Req)[1]

        assert not _has_placeholder(detail.loc)
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    def test_a_set_can_not_be_indexed(self):
        detail = convert_with_error_detail({1, 'x'}, Set[int])[1]

        assert isinstance(detail, ErrorInfoDetail)
        # msgspec reports a position of the set, which is the order the set
        # iterator happened to hand the item over: the position itself depends on
        # the hash seed, so only its shape is asserted here
        assert len(detail.loc) == 1
        assert type(detail.loc[0]) is int
        assert not _has_placeholder(detail.loc)
        # a set can not be indexed to reach the item that failed
        assert detail.loc_resolved is False


# --- False, the text has two readings ---


class TestTwoReadingsOfOneText:
    """The text spells a declared name and a path into another field at once."""

    def test_both_readings_hold(self):
        detail = convert_with_error_detail(
            {'inner': {'name': 5}, 'inner.name': 'bad'}, InnerAlias)[1]

        # `inner` is an entry of the split path and `inner.name` is a declared
        # name the same text spells: nothing says which one msgspec wrote
        assert detail.loc == ('inner', 'name')
        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False

    def test_the_alias_alone_is_the_location(self):
        detail = convert_with_error_detail({'inner.name': 'bad'}, InnerAlias)[1]

        assert detail.loc == ('inner.name',)
        assert detail.error_value == 'bad'
        assert detail.loc_resolved is True

    def test_the_path_alone_is_the_location(self):
        detail = convert_with_error_detail({'inner': {'name': 'bad'}}, InnerAlias)[1]

        assert detail.loc == ('inner', 'name')
        assert detail.error_value == 'bad'
        assert detail.loc_resolved is True

    def test_a_source_object_reads_the_same_text(self):
        class Source:
            def __init__(self):
                self.inner = Inner(name=5)
                setattr(self, 'inner.name', 'bad')

        detail = convert_with_error_detail(Source(), InnerAlias, from_attributes=True)[1]

        assert detail.loc == ('inner', 'name')
        assert detail.loc_resolved is False

    def test_the_repair_family_writes_nowhere(self):
        data = {'inner': {'name': 5}, 'inner.name': 'bad'}

        _, errors = convert_with_default(data, InnerAlias)

        assert [e.loc for e in errors] == [('inner', 'name')]
        assert errors[0].loc_resolved is False
        assert data == {'inner': {'name': 5}, 'inner.name': 'bad'}


# --- True, the walk reached the location ---


class TestAWalkedLocationIsConfirmed:
    def test_a_nested_field(self):
        detail = load_json_with_error_detail(b'{"inner": {"name": "bad"}}', Nested)[1]

        assert detail.loc == ('inner', 'name')
        assert detail.error_value == 'bad'
        assert detail.loc_resolved is True
        assert detail.error_value_resolved is True

    def test_a_dict_entry(self):
        detail = load_json_with_error_detail(b'{"m": {"apple": "bad"}}', DictOfInt)[1]

        assert detail.loc == ('m', 'apple')
        assert detail.error_value == 'bad'
        assert detail.loc_resolved is True


# --- The flag is the one a caller acts on ---


class TestTheFlagAndTheValueStayInStep:
    """A value is only collected at a location that was confirmed."""

    @pytest.mark.parametrize('payload, model', [
        (b'{"m": {"...": "bad"}}', DictOfInt),
        (b'{"inner": {"name": "bad"}}', Nested),
        (b'{"a": "bad", "b": 1', Req),
    ])
    def test_a_value_implies_a_confirmed_location(self, payload, model):
        detail = load_json_with_error_detail(payload, model)[1]

        assert detail.loc_resolved or not detail.error_value_resolved

    def test_a_payload_that_was_not_walked_carries_no_value(self):
        detail = load_json_with_error_detail(b'{"a": "bad", "b": 1', Req)[1]

        assert detail.loc_resolved is False
        assert detail.error_value_resolved is False
