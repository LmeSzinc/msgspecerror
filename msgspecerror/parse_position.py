"""
Count the array positions a model reads

A model that msgspec decodes from an array of a fixed length addresses its values
by position: an `array_like` struct one per field, a NamedTuple one per named
field, a fixed-size tuple one per type argument. Nothing else does, and that is
what tells a trailing item no position reads, which the repair may delete, apart
from one a `Meta(max_length=...)` sequence still reads as a value.

`get_position_count()` picks between the two rules by model kind.
`get_default()` and `_get_item_model()` ask the tuple one directly, because both
already hold the resolved `(origin, args)` of a typehint and would only resolve
it a second time.

Every rule answers NODEFAULT when the model declares no fixed number of positions.
"""
from msgspec import NODEFAULT

# The model kinds `is_struct_like()` names that are decoded from an object and can
# not be a tuple, so they declare no array positions and none of them can hide one
_NO_POSITION_KINDS = frozenset(('dataclass', 'typeddict', 'attrs'))


def get_position_count(model, known_struct_type=None, unwrap=True):
    """
    Count the array positions a model declares, by kind

    Only a model that msgspec decodes from an array of a fixed length declares
    positions: an `array_like` struct one per field, a NamedTuple one per named
    field, a fixed-size tuple one per type argument. A `Meta(max_length=...)`
    sequence is not one of them even though it reports the same array length
    error, because its items past the limit are still values it reads.

    Two numbers come back because a tagged struct puts its tag in the array ahead
    of the fields: msgspec reports the field count as the length limit, while the
    array holds one item more.

    The kind is probed rather than walked when the caller does not name it: a
    struct is the only model kind that declares positions and carries a class
    attribute of its own, so one `__struct_config__` read settles it, and only a
    model that is no struct pays for `origin_args()`. `is_struct_like()` walks
    every kind and is not needed here at all.

    The cases a caller can be in are answered apart, so no case is judged twice,
    and a kind that can not be a tuple never reaches the tuple rule: the kind is
    unnamed, the kind is a struct, the kind is one of the object kinds, or the kind
    is a tuple spelling.

    Args:
        model: A model class, a fixed-size tuple typehint, or a parametrized
            generic alias of one
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it. `'dataclass'`,
            `'typeddict'` and `'attrs'` are answered without reading the model at
            all, because none of them can be a tuple
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        tuple[int, int] | NODEFAULT: The count msgspec reports as the length
            limit, and the number of items the model reads from the array.
            NODEFAULT when the model declares no fixed number of positions
    """
    if known_struct_type is None:
        # Unnamed kind, so the probe decides: an `array_like` struct answers here,
        # and anything else is left to the tuple rule. Probing first keeps the
        # common caller, which holds an `array_like` struct, off `origin_args()`
        positions = get_struct_position_count(model, unwrap=unwrap)
        if positions is not NODEFAULT:
            return positions
        return _get_tuple_positions(model)

    if known_struct_type == 'struct':
        # A struct declares positions only through `array_like`, and no tuple rule
        # can apply to it, so this is the whole answer and there is nothing to fall
        # back to when the struct is decoded from an object
        return get_struct_position_count(model, unwrap=unwrap)

    if known_struct_type in _NO_POSITION_KINDS:
        # A dataclass, a TypedDict and an attrs class are all decoded from an object
        # and none of them can be a tuple, so the model needs no reading at all
        return NODEFAULT

    # `'namedtuple'` is a tuple, and `''` may still name a plain `Tuple[int, str]`,
    # so those two are the ones the tuple rule has to answer
    return _get_tuple_positions(model)


def get_struct_position_count(model, unwrap=True):
    """
    Count the array positions an `array_like` struct reads

    The two numbers differ only for a tagged struct: the tag holds the first
    position but is no field, so msgspec counts the fields while the array holds
    one item more. Everything that compares against the length msgspec reports
    wants the first number, everything that slices the array wants the second.

    Args:
        model: An `array_like=True` struct class, or a parametrized generic alias of one
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        tuple[int, int] | NODEFAULT: The field count msgspec reports, and the
            number of items the struct reads from the array. NODEFAULT when the
            struct is decoded from an object, so its positions are no array ones
    """
    struct_model = model
    if not isinstance(struct_model, type):
        # A hugging typehint (`Annotated`, a parametrized alias) forwards no class
        # attribute, and asking it for one walks the whole alias chain, so the
        # origin class is read instead. An alias whose origin is no class (e.g.
        # `Annotated[List[int], ...]`) is no struct either, and answering that here
        # is what keeps the common non-struct case down to two attribute reads
        origin = getattr(struct_model, '__origin__', None) if unwrap else None
        if not isinstance(origin, type):
            return NODEFAULT
        struct_model = origin
    config = getattr(struct_model, '__struct_config__', None)
    if config is None or not config.array_like:
        return NODEFAULT
    fields = getattr(struct_model, '__struct_fields__', None)
    if fields is None:
        return NODEFAULT
    declared = len(fields)
    if config.tag is not None:
        # The tag holds position 0, the fields start one past it
        return declared, declared + 1
    return declared, declared


def get_tuple_position_count(origin, args):
    """
    Count the positions a tuple-shaped typehint declares by order

    A NamedTuple declares one position per named field, and a fixed-size tuple
    one per type argument, so both read a fixed number of items from an array. A
    bare `tuple` and a variable-length `tuple[int, ...]` accept any number and
    declare none.

    This is the one place the rule lives. `get_default()` asks it whether to
    guess every item, `_get_item_model()` whether an index names one of them, and
    `get_position_count()` whether a trailing item belongs to no position at all.

    Args:
        origin (type): Origin of the typehint, as `origin_args()` returns it
        args (tuple | None): Arguments of the typehint, as `origin_args()` returns
            it. `origin_args()` already reduces an empty `Tuple[()]` to no argument
            rather than to one empty-tuple argument, which is what makes it count
            as zero positions while a bare `tuple` counts as none

    Returns:
        int | NODEFAULT: One per declared position, NODEFAULT when the typehint is
            no tuple or declares no fixed number of positions
    """
    if origin is tuple:
        # The plain `tuple` case needs no class walk at all
        if args is None or Ellipsis in args:
            return NODEFAULT
        return len(args)
    if not isinstance(origin, type) or not issubclass(origin, tuple):
        return NODEFAULT
    fields = getattr(origin, '_fields', None)
    if fields is None:
        return NODEFAULT
    # A NamedTuple names its positions, one per field
    return len(fields)


def _get_tuple_positions(model):
    """
    Count the positions of a model that is no struct, through the tuple rule

    A NamedTuple and a fixed-size tuple share that rule, and it answers NODEFAULT
    for a bare or variable-length tuple. The result is paired so that every branch
    of `get_position_count()` returns the same two numbers.

    The import is deferred because `parse_type` reads the tuple rule from this
    module, so a module level one would be a cycle. Nothing else here imports it.

    Args:
        model: A NamedTuple, a tuple typehint, or a parametrized generic alias of one

    Returns:
        tuple[int, int] | NODEFAULT: The two counts, which are equal for a tuple, or
            NODEFAULT when the model declares no fixed number of positions
    """
    from .parse_type import origin_args

    count = get_tuple_position_count(*origin_args(model))
    if count is NODEFAULT:
        return NODEFAULT
    # A tuple has no tag, so the count msgspec reports is the count it reads
    return count, count
