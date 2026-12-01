"""
Field access for every model kind msgspec can decode into

The model kinds do not share a representation: a struct has encode names and can
be decoded from an array, a NamedTuple is always decoded from an array, a
TypedDict is a plain dict, and a dataclass or attrs class is an object with
attributes. Each kind keeps its own module, and this one picks the right one
from `is_struct_like()`.
"""
from .parse_model_attrs import (
    get_attrs_field_default, get_attrs_field_names, get_attrs_field_typehint, get_attrs_model_changes, has_attrs_field
)
from .parse_model_dataclass import (
    get_dataclass_field_default, get_dataclass_field_names, get_dataclass_field_typehint, get_dataclass_model_changes,
    has_dataclass_field
)
from .parse_model_namedtuple import (
    get_namedtuple_field_default, get_namedtuple_field_names, get_namedtuple_field_typehint,
    get_namedtuple_model_changes, has_namedtuple_field
)
from .parse_model_struct import (
    get_struct_encode_name, get_struct_field_default, get_struct_field_name, get_struct_field_names,
    get_struct_field_typehint, get_struct_model_changes, has_struct_field, is_struct_arraylike
)
from .parse_model_typeddict import (
    get_typeddict_field_default, get_typeddict_field_names, get_typeddict_field_typehint, get_typeddict_model_changes,
    has_typeddict_field
)
from .parse_type import is_struct_like


def is_arraylike(model, known_struct_type=None, unwrap=True):
    """
    Check whether a model is decoded from an array instead of an object

    An `array_like=True` struct and a NamedTuple are encoded as arrays, so an
    error location addresses their fields by position.

    Args:
        model: A model class, or a parametrized generic alias of one
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        bool: True for an `array_like=True` struct or a NamedTuple
    """
    if known_struct_type is None:
        known_struct_type = is_struct_like(model, unwrap=unwrap)
    if known_struct_type == 'struct':
        return is_struct_arraylike(model, unwrap=unwrap)
    return known_struct_type == 'namedtuple'


def get_field_name(model, name, known_struct_type=None, unwrap=True):
    """
    Resolve a name to the field name (Python attribute name)

    Only a `msgspec.Struct` renames a field, so only a struct can be asked: the
    other kinds take the attribute name as it is, and there is nothing to
    resolve.

    Args:
        model: A `msgspec.Struct` class, or a parametrized generic alias of one
        name (str): Field name or encode name (serialization name)
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        str: field name

    Raises:
        AttributeError: if `model` is not a struct, or has no such field
    """
    if known_struct_type is not None and known_struct_type != 'struct':
        raise AttributeError(f'Type {model} has no field name to resolve, it is a {known_struct_type}')

    return get_struct_field_name(model, name, unwrap=unwrap)


def get_field_typehint(model, name, known_struct_type=None, unwrap=True):
    """
    Get the typehint of a field of any model kind msgspec can decode into

    Args:
        model: A `msgspec.Struct`, dataclass, TypedDict, NamedTuple or attrs
            class, or a parametrized generic alias of one
        name (str | int): Field name, encode name (a struct field only, the other
            kinds can not be renamed), or the position of the field in a model
            decoded from an array (`array_like=True` struct, NamedTuple)
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it: `is_struct_like`
            is skipped then. A wrong value reads the wrong kind
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        Any: typehint of the field

    Raises:
        AttributeError: if failed
    """
    if known_struct_type is None:
        known_struct_type = is_struct_like(model, unwrap=unwrap)

    if known_struct_type == 'struct':
        return get_struct_field_typehint(model, name, unwrap=unwrap)
    if known_struct_type == 'dataclass':
        return get_dataclass_field_typehint(model, name, unwrap=unwrap)
    if known_struct_type == 'typeddict':
        return get_typeddict_field_typehint(model, name, unwrap=unwrap)
    if known_struct_type == 'namedtuple':
        return get_namedtuple_field_typehint(model, name, unwrap=unwrap)
    if known_struct_type == 'attrs':
        return get_attrs_field_typehint(model, name, unwrap=unwrap)

    raise AttributeError(f'Type {model} is not a struct-like model')


def get_field_names(model, known_struct_type=None, unwrap=True):
    """
    Return the names msgspec writes into an error path for this model

    A struct field is written by its encode name, a tagged struct writes its tag
    field as well, and every other model kind writes its keys as they are. A
    model decoded from an array (an `array_like=True` struct, a NamedTuple) is
    addressed by position, so it has no name to write and the answer is empty.

    Args:
        model: A `msgspec.Struct`, dataclass, TypedDict, NamedTuple or attrs
            class, or a parametrized generic alias of one
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        tuple[str]: The names a path can hold for this model, in declaration order

    Raises:
        AttributeError: if `model` is not a struct-like model
    """
    if known_struct_type is None:
        known_struct_type = is_struct_like(model, unwrap=unwrap)

    if known_struct_type == 'struct':
        return get_struct_field_names(model, unwrap=unwrap)
    if known_struct_type == 'dataclass':
        return get_dataclass_field_names(model, unwrap=unwrap)
    if known_struct_type == 'typeddict':
        return get_typeddict_field_names(model, unwrap=unwrap)
    if known_struct_type == 'namedtuple':
        return get_namedtuple_field_names(model, unwrap=unwrap)
    if known_struct_type == 'attrs':
        return get_attrs_field_names(model, unwrap=unwrap)

    raise AttributeError(f'Type {model} is not a struct-like model')


def get_encode_name(model, name, known_struct_type=None, unwrap=True):
    """
    Resolve a field name to the name msgspec reads a mapping by

    Only a `msgspec.Struct` renames a field, so only a struct has two names for
    one field: the Python attribute name a source object is read by, and the
    encode name a decoded mapping and an error path use. Every other kind has no
    rename, so the name is its own key.

    Args:
        model: A `msgspec.Struct`, dataclass, TypedDict, NamedTuple or attrs
            class, or a parametrized generic alias of one
        name (str): Field name or encode name
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        str: The encode name, `name` itself when it already is one, when the
            model has no rename, or when it declares no field by that name
    """
    if known_struct_type is None:
        known_struct_type = is_struct_like(model, unwrap=unwrap)

    if known_struct_type == 'struct':
        return get_struct_encode_name(model, name, unwrap=unwrap)
    return name


def has_field(model, name, known_struct_type=None, unwrap=True):
    """
    Check whether a model reads a payload key as one of its fields

    The name has to be the one msgspec matches a payload key against, which is the
    encode name of a struct field rather than its attribute name: a renamed field
    rejects the attribute name as an unknown field. A tagged struct reads its tag
    field too. Every other model kind has no rename, so the field name is the key.

    Args:
        model: A `msgspec.Struct`, dataclass, TypedDict, NamedTuple or attrs
            class, or a parametrized generic alias of one
        name (str): Payload key, as the input and the error path spell it
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        bool: True when the model declares a field under this payload key

    Raises:
        AttributeError: if `model` is not a struct-like model
    """
    if known_struct_type is None:
        known_struct_type = is_struct_like(model, unwrap=unwrap)

    if known_struct_type == 'struct':
        return has_struct_field(model, name, unwrap=unwrap)
    if known_struct_type == 'dataclass':
        return has_dataclass_field(model, name, unwrap=unwrap)
    if known_struct_type == 'typeddict':
        return has_typeddict_field(model, name, unwrap=unwrap)
    if known_struct_type == 'namedtuple':
        return has_namedtuple_field(model, name, unwrap=unwrap)
    if known_struct_type == 'attrs':
        return has_attrs_field(model, name, unwrap=unwrap)

    raise AttributeError(f'Type {model} is not a struct-like model')


def get_field_default(
        model, name, validate=False, guess_default=False, known_struct_type=None, unwrap=True
):
    """
    Get the default of a field of any model kind msgspec can decode into

    Args:
        model: A `msgspec.Struct`, dataclass, TypedDict, NamedTuple or attrs
            class, or a parametrized generic alias of one
        name (str | int): Field name, encode name (a struct field only, the other
            kinds can not be renamed), or the position of the field in a model
            decoded from an array (`array_like=True` struct, NamedTuple)
        validate (bool): False by default. If True, the default value is checked
            against the field typehint with `msgspec.convert`, and a default
            msgspec rejects as an explicit value returns NODEFAULT
        guess_default (bool): False by default. If True, a field that has no
            accepted default falls back to a value guessed from its typehint
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it: `is_struct_like`
            is skipped then. A wrong value reads the wrong kind
        unwrap (bool): True by default, a parametrized generic alias is unwrapped
            to its origin class. Pass False when `model` is already unwrapped

    Returns:
        Any | NODEFAULT: default value of given field, or a guessed value when
            allowed. NODEFAULT if the field has no default, or if its default can
            not be constructed

    Raises:
        AttributeError: if failed
    """
    if known_struct_type is None:
        known_struct_type = is_struct_like(model, unwrap=unwrap)

    if known_struct_type == 'struct':
        return get_struct_field_default(
            model, name, validate=validate, guess_default=guess_default, unwrap=unwrap)
    if known_struct_type == 'dataclass':
        return get_dataclass_field_default(
            model, name, validate=validate, guess_default=guess_default, unwrap=unwrap)
    if known_struct_type == 'typeddict':
        return get_typeddict_field_default(
            model, name, validate=validate, guess_default=guess_default, unwrap=unwrap)
    if known_struct_type == 'namedtuple':
        return get_namedtuple_field_default(
            model, name, validate=validate, guess_default=guess_default, unwrap=unwrap)
    if known_struct_type == 'attrs':
        return get_attrs_field_default(
            model, name, validate=validate, guess_default=guess_default, unwrap=unwrap)

    raise AttributeError(f'Type {model} is not a struct-like model')


def get_model_changes(old, new, known_struct_type=None):
    """
    Compare two instances of the same model field by field

    The values are read from the instances, so the kind only decides which field
    list is walked.

    Args:
        old: Original instance
        new: New instance of the same model
        known_struct_type (str): Defaults to None. The model kind as returned by
            `is_struct_like()`, when the caller already knows it: the lookup is
            skipped then. A wrong value reads the wrong kind

    Returns:
        dict[str, Any]: Dict of `{field_name: value_from_new}` for the fields
            whose values differ. Nested objects are compared by `==`, not
            recursed into. A TypedDict key that only one instance holds counts as
            a difference.

    Raises:
        TypeError: If `old` is not an instance of a model kind
        AttributeError: If `new` is a different model missing a field
    """
    if known_struct_type is None:
        # A TypedDict instance is a plain dict, its class carries none of the
        # model metadata, so the type alone can not name the kind
        known_struct_type = 'typeddict' if type(old) is dict else is_struct_like(type(old))

    if known_struct_type == 'struct':
        return get_struct_model_changes(old, new)
    if known_struct_type == 'dataclass':
        return get_dataclass_model_changes(old, new)
    if known_struct_type == 'typeddict':
        return get_typeddict_model_changes(old, new)
    if known_struct_type == 'namedtuple':
        return get_namedtuple_model_changes(old, new)
    if known_struct_type == 'attrs':
        return get_attrs_model_changes(old, new)

    raise TypeError(
        f"Both arguments must be instances of a struct-like model, got {type(old).__name__}"
    )
