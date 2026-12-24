"""Shared fragment choices fixtures and assertions."""
from markush.substituents.fragments.choices import build_book
from markush.substituents.fragments.index import fragment_index
from markush.substituents.drawing.catalog import catalog
from tests.support.review_examples import series
from tests.support.fragment_networks import dataset


def prepare(core=None, values=None):
    data = dataset(*(series("12") if core is None else (core, values)))
    trial = catalog(data)
    trial["_fragment_index"] = fragment_index(data, trial)
    book = build_book(data, trial)
    trial["_fragment_book"] = book
    return data, trial, book


def pick(fragment, n, ids=None):
    cut, = [c for c in fragment["cuts"] if len(c["segments"][0]["atoms"]) == n]
    return dict(fragment=fragment["id"], cut=cut["id"], ids=ids or list(cut["options_by_id"]))
