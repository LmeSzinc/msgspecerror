"""The repair family hands back a located detail, not a bare error.

A repair deletes or replaces the entry an error names, so the offending value is
gone by the time a caller reads the error: the one thing the family can report is
where the entry was. That answer is an `ErrorInfoDetail` — the type the detail
family already returns — so a caller reads `loc_resolved` instead of scanning
`loc` for a placeholder.

The flag is one-directional, as the detail family's is:
`loc_resolved is True` promises every segment addresses the input;
`loc_resolved is False` promises nothing.
"""
from typing import Dict

import msgspec
import pytest
from msgspec import UNSET, Struct

from msgspecerror import (
    ErrorInfo, ErrorInfoDetail, convert_with_default, load_json_with_default, load_msgpack_with_default
)
from msgspecerror.const import ErrorType

# --- Test Models ---


class Repairable(Struct):
    """Every field has a default, the failing value is replaced."""
    a: int = 42
    b: str = 'x'


class Required(Struct):
    """A missing required field can not be repaired, the call gives up."""
    a: int


class Boom(Struct):
    """A `__post_init__` that fails on the repaired object ends the call."""
    a: int = 0

    def __post_init__(self):
        raise ValueError('boom')


# --- Entry points, all failing at the same field ---

ENTRY_POINTS = [
    ('convert', lambda: convert_with_default({'a': 'bad'}, Repairable)),
    ('json', lambda: load_json_with_default(b'{"a": "bad"}', Repairable)),
    ('msgpack', lambda: load_msgpack_with_default(
        msgspec.msgpack.encode({'a': 'bad'}), Repairable)),
]


class TestTheRepairFamilyCollectsDetails:
    """Every collected error is an `ErrorInfoDetail` with an honest flag."""

    @pytest.mark.parametrize('name,call', ENTRY_POINTS, ids=[name for name, _ in ENTRY_POINTS])
    def test_the_collected_error_is_a_detail(self, name, call):
        """The type is the concrete one, so a caller can read the flags."""
        result, errors = call()

        assert result == Repairable()
        assert len(errors) == 1
        error = errors[0]
        assert type(error) is ErrorInfoDetail
        # Still an `ErrorInfo`, so a caller that only reads msg / type / loc keeps working
        assert isinstance(error, ErrorInfo)

    @pytest.mark.parametrize('name,call', ENTRY_POINTS, ids=[name for name, _ in ENTRY_POINTS])
    def test_a_repaired_field_is_a_located_detail(self, name, call):
        """The walk found the field it replaced, so the location is concrete."""
        result, errors = call()

        error = errors[0]
        assert error.type is ErrorType.TYPE_MISMATCH
        assert error.loc == ('a',)
        assert error.loc_resolved is True

    @pytest.mark.parametrize('name,call', ENTRY_POINTS, ids=[name for name, _ in ENTRY_POINTS])
    def test_no_value_is_collected(self, name, call):
        """The value was replaced before the error is handed over, so none is reported."""
        result, errors = call()

        error = errors[0]
        assert error.error_value is UNSET
        assert error.error_value_resolved is False

    def test_guess_default_is_located_too(self):
        """Guessing a default instead of deleting keeps the same location."""
        result, errors = load_json_with_default(b'{"a": "bad"}', Repairable, guess_default=True)

        assert result == Repairable()
        error = errors[0]
        assert type(error) is ErrorInfoDetail
        assert error.loc == ('a',)
        assert error.loc_resolved is True

    def test_a_dict_placeholder_becomes_the_key_it_found(self):
        """The walk names the entry, so no placeholder is left in the location."""
        result, errors = load_json_with_default(b'{"m": {"k": "bad"}}', Dict[str, Dict[str, int]])

        assert result == {'m': {}}
        error = errors[0]
        assert error.loc == ('m', 'k')
        assert error.loc_resolved is True
        # A placeholder would be a marker object, not a name msgspec can encode
        assert all(type(part) is str for part in error.loc)

    def test_a_unicode_replacement_is_a_located_detail(self):
        """The bytes repair reports each rewritten string by its path."""
        result, errors = load_json_with_default(b'{"a": 1, "b": "x\xffy"}', Repairable)

        assert result == Repairable(a=1, b='x\ufffdy')
        error = errors[0]
        assert type(error) is ErrorInfoDetail
        assert error.type is ErrorType.UNICODE_DECODE_ERROR
        assert error.loc == ('b',)
        assert error.loc_resolved is True


class TestAGivenUpRepair:
    """A call that can not be repaired does not claim a location for the error."""

    def test_the_unrepaired_error_is_not_claimed(self):
        """A missing required field has no default, so the walk proves nothing."""
        result, errors = load_json_with_default(b'{"b": "x"}', Required)

        assert result is msgspec.NODEFAULT
        error = errors[0]
        assert type(error) is ErrorInfoDetail
        assert error.type is ErrorType.MISSING_FIELD
        assert error.loc == ('a',)
        assert error.loc_resolved is False

    def test_a_synthetic_rejection_is_a_detail_too(self):
        """The family's own errors share the type, so the list has one shape."""
        result, errors = load_json_with_default(b'{"a": "bad"}', Boom)

        assert result is msgspec.NODEFAULT
        # The field was located before the rebuilt object failed to construct
        located, rejected = errors
        assert type(located) is ErrorInfoDetail
        assert located.loc_resolved is True
        assert type(rejected) is ErrorInfoDetail
        assert rejected.type is ErrorType.INPUT_REJECTED
        assert rejected.loc == ()
        assert rejected.loc_resolved is False


class TestTheDetailIsDeliverable:
    """What the caller gets can be encoded and logged like any detail."""

    def test_encodes_to_json(self):
        result, errors = load_json_with_default(b'{"a": "bad"}', Repairable)

        encoded = msgspec.json.encode(errors[0])

        assert b'"loc":["a"]' in encoded
        assert b'"loc_resolved":true' in encoded
        # No value was collected, so the key is left out of the payload
        assert b'error_value' not in encoded

    def test_logs_a_fixed_key_set(self):
        result, errors = load_json_with_default(b'{"a": "bad"}', Repairable)

        record = errors[0].to_log_dict()

        assert record['loc'] == ('a',)
        assert record['loc_resolved'] is True
        assert record['error_value'] is None
        assert record['error_value_resolved'] is False
