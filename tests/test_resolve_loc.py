"""
The parser that reads a path text with the model's names in hand

msgspec writes a field by its encode name, so `item.name` is one name that looks
like two segments and `[...]` is one name that looks like a dict placeholder. The
parser reads text only: it is given the path text of the current level and the
names that may stand there, and it yields every name the text starts with, plus
the text left for the next level. It never sees a model, the data, a prefix, or
which reading is the right one: the caller walks one level at a time and keeps
the location itself.

`msgspecerror.resolve_loc.iter_sub_loc()` is that parser. Nothing consumes it
yet: the walk that will choose between its candidates is a separate step.
"""
from msgspecerror.resolve_loc import iter_sub_loc


class TestTheSeparator:
    """A name is spelled `.` + name, and the dot is never removed first."""

    def test_a_name_is_matched_after_the_separator(self):
        assert list(iter_sub_loc('.item.name', ('item.name',))) == [
            ('item.name', ''),
        ]

    def test_the_separator_is_part_of_the_match(self):
        # `item.name` alone is not a path msgspec writes for a field: the field
        # is written with the dot in front of its name
        assert list(iter_sub_loc('item.name', ('item.name',))) == []

    def test_a_name_that_itself_starts_with_a_dot(self):
        # A field named `.x` is written as `$..x`, one dot of separator and the
        # name as it is
        assert list(iter_sub_loc('..x', ('.x',))) == [('.x', '')]

    def test_a_name_that_is_one_dot(self):
        # A field named `.` is written as `$..`
        assert list(iter_sub_loc('..', ('.',))) == [('.', '')]

    def test_a_name_that_is_dots(self):
        # A field named `...` is written as `$....`
        assert list(iter_sub_loc('....', ('...',))) == [('...', '')]

    def test_two_dots_are_both_readings(self):
        # `$..` is a field named `.` and it is also two empty names. The parser
        # offers the first, the blind split already offers the second, and the
        # dot is what keeps them apart
        assert list(iter_sub_loc('..', ('.', ''))) == [('.', '')]

    def test_the_empty_name_is_left_to_the_blind_split(self):
        # `$.` is a field named `""`. It is spelled with no character of its own,
        # so a candidate for it would consume the separator and say nothing
        assert list(iter_sub_loc('.', ('',))) == []

    def test_an_empty_text_spells_nothing(self):
        assert list(iter_sub_loc('', ('a.b', '[...]'))) == []


class TestWhichNamesAreTried:
    """A name is tried when the blind split can not produce it, and matched whole."""

    def test_a_name_without_path_syntax_is_skipped(self):
        # The blind split already reads it correctly
        assert list(iter_sub_loc('.name', ('name',))) == []

    def test_a_dotted_name_is_matched_as_one_name(self):
        assert list(iter_sub_loc('.item.name', ('item.name',))) == [
            ('item.name', ''),
        ]

    def test_a_bracket_name_is_matched_as_one_name(self):
        assert list(iter_sub_loc('.[...]', ('[...]',))) == [
            ('[...]', ''),
        ]

    def test_a_name_with_both_a_dot_and_a_bracket(self):
        assert list(iter_sub_loc('.user[0]name', ('user[0]name',))) == [
            ('user[0]name', ''),
        ]

    def test_an_unbalanced_bracket_is_still_a_name(self):
        # The text can not be a placeholder, but a name may hold the bracket
        assert list(iter_sub_loc('.items[0', ('items[0',))) == [
            ('items[0', ''),
        ]

    def test_a_name_that_the_text_does_not_start_with(self):
        assert list(iter_sub_loc('.ab', ('a.b',))) == []

    def test_a_name_longer_than_the_text(self):
        assert list(iter_sub_loc('.items', ('items[0]',))) == []


class TestWhatFollowsTheName:
    """One result is one level: the name, and the text the next level reads."""

    def test_the_text_after_the_name_is_returned(self):
        assert list(iter_sub_loc('.items[0].item.name', ('items[0]',))) == [
            ('items[0]', '.item.name'),
        ]

    def test_the_end_of_the_text_leaves_an_empty_rest(self):
        assert list(iter_sub_loc('.item.name', ('item.name',))) == [
            ('item.name', ''),
        ]

    def test_the_result_holds_no_location(self):
        # The caller keeps what it has read; this level does not report it back
        result = list(iter_sub_loc('.item.name', ('item.name',)))
        assert result == [('item.name', '')]
        assert all(isinstance(part, str) for part in result[0])

    def test_a_name_prefix_and_a_longer_name_are_both_candidates(self):
        # Two optimistic readings. The rests differ, so a caller can tell them
        # apart without a verdict
        assert list(iter_sub_loc('.item.name', ('item.', 'item.name'))) == [
            ('item.', 'name'),
            ('item.name', ''),
        ]


class TestTheCandidateSet:
    """The set is fixed by the text and the names, nothing else."""

    def test_it_does_not_depend_on_the_name_order(self):
        text, names = '.item.name', ('item.name', 'item.', 'item[0]')
        assert set(iter_sub_loc(text, names)) \
            == set(iter_sub_loc(text, tuple(reversed(names))))

    def test_it_yields_a_generator_not_a_list(self):
        result = iter_sub_loc('.item.name', ('item.name',))
        assert not isinstance(result, list)
        assert list(result) == [('item.name', '')]

    def test_it_yields_nothing_when_no_name_matches(self):
        assert list(iter_sub_loc('.a.b.c', ('x.y', 'z[0]'))) == []

    def test_the_same_text_is_read_the_same_at_every_level(self):
        # The parser has no idea which level it is called for, so the second
        # level of a nested path is read exactly like the first
        rest = dict(iter_sub_loc('.inner.name', ('inner', 'inner.name')))['inner.name']
        assert rest == ''
        assert list(iter_sub_loc('.inner.name', ('inner.name',))) == [('inner.name', '')]
