from collections import deque
from typing import Any

from .const import ErrorType
from .parse_error import ErrorInfoDetail


def _collect_unicode_replace(obj: Any) -> "list[ErrorInfoDetail]":
    """
    Iteratively finds all locations within a Python object that contain a
    Unicode replacement character (U+FFFD). Use this after decoding JSON data
    with ``errors='replace'`` to enumerate the fields that had invalid UTF-8.

    Args:
        obj: A Python object decoded from JSON (or equivalent) to scan.

    Returns:
        A list of ``ErrorInfoDetail`` objects, one per string field that contains
        at least one U+FFFD replacement character. Each error has
        ``type=ErrorType.UNICODE_DECODE_ERROR`` and a ``loc`` pointing to the
        field path. The path is built by the traversal itself, so it is concrete
        and `loc_resolved` is True; no value is collected, the string was
        rewritten in place.
    """
    obj_type = type(obj)

    # --- Guard Clauses for Non-Container Root Objects ---
    if obj_type is str:
        if '\ufffd' in obj:
            error = ErrorInfoDetail(
                'Invalid UTF-8 sequence in root',
                type=ErrorType.UNICODE_DECODE_ERROR, loc=(), loc_resolved=True)
            return [error]
        else:
            return []

    if obj_type is not dict and obj_type is not list:
        return []

    # --- Main Iterative Traversal for Containers ---
    errors = []
    stack = deque()
    stack.append((obj, ()))
    replacement_char = '\ufffd'

    while 1:
        new_stack = deque()
        for container, path in stack:
            if type(container) is dict:
                for key, value in container.items():
                    value_type = type(value)

                    if type(key) is str and replacement_char in key:
                        error = ErrorInfoDetail(
                            'Invalid UTF-8 sequence in dict key',
                            type=ErrorType.UNICODE_DECODE_ERROR, loc=path + (key,),
                            loc_resolved=True)
                        errors.append(error)

                    if value_type is str:
                        if replacement_char in value:
                            error = ErrorInfoDetail(
                                'Invalid UTF-8 sequence in dict value',
                                type=ErrorType.UNICODE_DECODE_ERROR, loc=path + (key,),
                                loc_resolved=True)
                            errors.append(error)
                    elif value_type is dict or value_type is list:
                        new_stack.append((value, path + (key,)))
            else:
                for i, item in enumerate(container):
                    item_type = type(item)

                    if item_type is str:
                        if replacement_char in item:
                            error = ErrorInfoDetail(
                                'Invalid UTF-8 sequence in list item',
                                type=ErrorType.UNICODE_DECODE_ERROR, loc=path + (i,),
                                loc_resolved=True)
                            errors.append(error)
                    elif item_type is dict or item_type is list:
                        new_stack.append((item, path + (i,)))

        if new_stack:
            stack = new_stack
        else:
            break

    return errors
