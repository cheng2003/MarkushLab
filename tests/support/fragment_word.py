"""Shared fragment word fixtures and assertions."""
from tests.support.fragment_choices_api import start, choose, commit
from tests.support.workspace_v2 import lab, post


def mixed(lab):
    client, root, path, draw = start(lab)
    request, trial, menu = draw(None)
    fragment, = menu["fragments"]
    exception = choose(trial, fragment, 1, ["012"])["selections"]
    first = post(client, path+"/preview", json=dict(request, selections=exception, lock=True))
    head = commit(client, path, None, first)
    request, trial, menu = draw(head)
    fragment, = menu["fragments"]
    second = post(client, path+"/preview", json=dict(request, **choose(trial, fragment, 2)))
    return client, root+"/revisions/"+commit(client, path, head, second)
