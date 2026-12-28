"""The refusals the API answers with (hmkit contract/spec.md §5): 404, 400, 403 and 409.

A refusal a person can read on a page is raised with a catalogue `key` (and its placeholders): the text
is the English one, so the JSON API answers exactly as before, and the page says it again in the
reader's language with `say` (hmkit blocks/i18n.md). Reason: the words live once, in `i18n/en.json`, not
in the raise site and again in a catalogue that would drift from it."""
from . import i18n


class _Said(Exception):
    def __init__(self, text: str = "", *, key: str | None = None, **kw):
        self.key, self.kw = key, kw
        super().__init__(i18n.translator("en")(key, **{k: str(v) for k, v in kw.items()}) if key else text)


class NotFound(_Said):
    pass


class Invalid(_Said):
    pass


class Forbidden(_Said):
    pass


class Conflict(_Said):
    pass


def say(x: BaseException, t) -> str:
    """The refusal in the reader's language; one without a key (an older raise site) reads as it was."""
    key = getattr(x, "key", None)
    if not key:
        return str(x)
    return t(key, **{k: say(v, t) if isinstance(v, _Said) else v for k, v in x.kw.items()})
