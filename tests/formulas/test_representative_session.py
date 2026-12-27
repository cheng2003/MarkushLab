"""Revalidate the session that initiated the preview even if the same user logs back in."""

import pytest

from markush.agents import model_policy
from markush.formulas.designs import proposals
from tests.support import workspace_v2
from tests.support.workspace_compare import comparison

lab = workspace_v2.lab


@pytest.mark.parametrize("point", ["queued", "pre_delivery", "reply", "switch", "repair", "local"])
def test_preview_stops_at_revocation_even_with_a_second_login(lab, monkeypatch, point):
    client, root, url, body, _ = comparison(lab)
    enabled = [True]
    sent = []
    seen = []
    monkeypatch.setattr(proposals, "can_advise", lambda feature: enabled[0])

    def logout():
        workspace_v2.post(client, "/api/logout")
        workspace_v2.post(client, "/api/login", json=dict(username="writer", password=lab[2]))

    def answer(prompt, **kwargs):
        seen.append(1)
        if point == "queued":
            logout()
        if point == "switch":
            enabled[0] = False
        assert kwargs["before_send"]()
        if point == "pre_delivery":
            logout()
        model_policy.check_delivery()
        sent.append(1)
        if point == "reply":
            logout()
        if point == "repair":
            enabled[0] = False
        return "not JSON", {}

    monkeypatch.setattr(proposals.workbuddy_sdk, "complete", answer)
    if point == "local":
        from markush.formulas.designs import trials

        old = trials.review_candidates

        def stop(*args, **kwargs):
            result = old(*args, **kwargs)
            logout()
            return result

        monkeypatch.setattr(trials, "review_candidates", stop)
    response = client.post(url + "/try", json={**body, "use_model": point != "local"})
    assert response.status_code == (409 if point in {"switch", "repair"} else 401)
    assert "proposals" not in response.json()
    assert len(sent) == int(point in {"repair", "reply"})
    assert len(seen) == int(point != "local")
    assert client.get(root + "/workspace").is_success
    model_policy.check_delivery()
