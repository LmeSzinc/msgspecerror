"""
Resolve the target type and the validation options of a public API call.

Every public family accepts either a typehint or a `msgspec` decoder. A decoder
carries the rules it validates with, and those rules have to be reused so a
value the caller's decode accepted is not repaired away by a stricter
`convert`. The format of the decoder also decides `str_keys`: json keys are
always strings, msgpack keys are not.

A decode that succeeds never reads those rules, so the load families do the
class check inline and call `get_decoder_model()` only once their decode has
failed. `_type_error()` stays the one builder of the wrong-format message, for
both the inline check and this module.
"""

from msgspec import convert
from msgspec.json import Decoder as JsonDecoder
from msgspec.msgpack import Decoder as MsgpackDecoder


def get_decoder_model(decoder_or_model, expected_decoder=None, options=None, caller=None):
    """
    Split a public API argument into its decoder, target type and options.

    The decoder classes can not be subclassed at all, so the type is compared
    exactly. That also avoids reading a `.type` attribute of an unrelated
    object, which is treated as a typehint.

    Args:
        decoder_or_model (type | Decoder): Target type, or a decoder to take
            `.type` / `.strict` / `.dec_hook` / format from
        expected_decoder (type | None): The decoder class a load family needs.
            With a decoder of the other format a TypeError is raised. Defaults
            to None, any decoder is accepted. A non-decoder value is never
            rejected, it is treated as a typehint.
        options (dict | None): Explicit options, they override the ones taken
            from the decoder. Defaults to None, no explicit option.
        caller (str | None): Name of the public function, used in the TypeError
            message. Defaults to None, the message then omits the name.

    Returns:
        tuple[Decoder | None, Any, dict]: (decoder, model, options). `decoder` is
        None when a typehint was passed, `model` is its `.type` otherwise, and
        `options` are the keyword arguments of the equivalent `convert` call.

    Raises:
        TypeError: if `expected_decoder` is given and the argument is a decoder
            of the other format
    """
    cls = type(decoder_or_model)
    if cls is JsonDecoder:
        if expected_decoder is MsgpackDecoder:
            raise TypeError(_type_error(caller, 'msgpack', 'json'))
        resolved = {
            'strict': decoder_or_model.strict,
            'dec_hook': decoder_or_model.dec_hook,
            # A json payload always carries string keys
            'str_keys': True,
        }
        model = decoder_or_model.type
    elif cls is MsgpackDecoder:
        if expected_decoder is JsonDecoder:
            raise TypeError(_type_error(caller, 'json', 'msgpack'))
        # Msgpack keys are not restricted to strings, `str_keys` stays off
        resolved = {
            'strict': decoder_or_model.strict,
            'dec_hook': decoder_or_model.dec_hook,
        }
        model = decoder_or_model.type
    else:
        # A typehint, or an object that only looks like a decoder. The options
        # come from **kwargs, a fresh dict per call, and nothing here mutates
        # them, so they are handed back as they are.
        return None, decoder_or_model, options or {}

    if options:
        resolved.update(options)
    return decoder_or_model, model, resolved


def probe_model(model, options=None):
    """
    Ask msgspec whether it can use the model and the conversion options.

    A bare `TypeError` from a decode or convert call does not say who got it
    wrong: msgspec reports a model it does not support and a value it can not
    read in exactly the same way. The model is the finite side of that
    question, so the failure path asks msgspec to build the same schema again
    without any data: a `TypeError` here means the model or an option is the
    caller's bug, while any other outcome means the schema was built and the
    data was the problem.

    Only a caller that holds a typehint probes. A decoder argument needs no
    check: a decoder that exists was built from a model msgspec already
    accepted, so the entry skips the probe when it was given one.

    `msgspec.convert` is the entry point used, not a decoder: a decoder is built
    once and decodes many times, so constructing one just to throw it away pays
    for state nothing here reads. Both go through the same schema build in the
    codec (`TypeNode_Convert`), so the verdict is the same. `convert` also
    validates the options of the failed call, which a decoder construction does
    not.

    Args:
        model (Any): The target type the entry resolved from its argument
        options (dict | None): Options of the equivalent `msgspec.convert`
            call. Defaults to None, no option

    Returns:
        TypeError | None: The refusal msgspec raises for the model or an
            option, None when the schema was built
    """
    try:
        convert(None, type=model, **(options or {}))
    except TypeError as error:
        return error
    except Exception:
        # The schema was built: msgspec got far enough to judge the probe value
        return None
    return None


def is_model_supported(model, options=None):
    """
    Check whether msgspec can use the model and the conversion options at all.

    Only a failure path calls this, so a call that succeeds pays nothing, and
    only a typehint needs it: see `probe_model()`.

    Args:
        model (Any): The target type the entry resolved from its argument
        options (dict | None): Options of the equivalent `msgspec.convert`
            call. Defaults to None, no option

    Returns:
        bool: True when msgspec can build the schema, False when it refuses
            the model or an option with `TypeError`
    """
    return probe_model(model, options) is None


def _type_error(caller, wanted, received):
    """
    Build the TypeError message of a decoder of the wrong format.

    Args:
        caller (str | None): Name of the public function, None to omit it
        wanted (str): Format the caller needs, 'json' or 'msgpack'
        received (str): Format that was passed

    Returns:
        str: The message
    """
    prefix = f'{caller}() ' if caller else ''
    return f'{prefix}requires a msgspec.{wanted}.Decoder, got a msgspec.{received}.Decoder'
