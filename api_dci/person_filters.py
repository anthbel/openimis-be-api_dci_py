"""
Person filters: the persons another module withholds from a caller.

A filter is registered by dotted path through `register_person_filter`, from the `ready()` of the module that owns
the rule. The path names a callable `(user, persons) -> persons`: given the calling account and an Individual
queryset, it returns that queryset narrowed to the persons the account may be shown.

Every filter applies to every caller, a superuser included, wherever the DCI API reads a person
(`person_search.visible_persons`). A person a filter leaves out is answered as one that does not exist.
"""
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

_filters = {}


def register_person_filter(dotted_path):
    """Resolve `dotted_path` and apply it to the persons a caller reads; registering a path again changes nothing.
    Raises ImproperlyConfigured when the path does not resolve to a callable."""
    if dotted_path in _filters:
        return
    try:
        person_filter = import_string(dotted_path)
    except Exception as exc:
        raise ImproperlyConfigured(f"Person filter {dotted_path!r} does not resolve: {exc}") from exc
    if not callable(person_filter):
        raise ImproperlyConfigured(f"Person filter {dotted_path!r} is not callable")
    _filters[dotted_path] = person_filter


def filter_persons(user, persons):
    """`persons` narrowed by every registered filter for `user`."""
    for person_filter in _filters.values():
        persons = person_filter(user, persons)
    return persons
