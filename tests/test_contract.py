"""C1: the screen and the backend must not drift apart without anyone noticing."""
import copy
import json

import pytest

from lexlabs.capabilities import CONTRACT, check, registry

NAME = "GET /api/scenarios/{name}"
APPROVE = "POST /api/actions/{action_id}/approve"


@pytest.fixture(scope="module")
def live():
    return registry()


@pytest.fixture
def contract():
    return json.loads(CONTRACT.read_text())


def test_screen_and_backend_agree(live, contract):
    result = check(live, contract)
    assert result["breaking"] == []
    assert (result["live"], result["wired"]) == (8, 8)


def drop(reg): reg["capabilities"].pop(APPROVE)
def rename(reg): reg["capabilities"][NAME]["gives"].remove("plan.numbers[].source")
def need_more(reg): reg["capabilities"][APPROVE]["needs"].append("pin")
def take_less(reg): reg["capabilities"][APPROVE]["takes"].remove("version")
def new_value(reg): reg["capabilities"][NAME]["values"]["plan.chosen"].append("teleport")


@pytest.mark.parametrize("change, message", [
    (drop, "no longer exists"), (rename, "no longer gives plan.numbers[].source"),
    (need_more, "now needs pin"), (take_less, "no longer takes version"),
    (new_value, "can now be 'teleport'")])
def test_each_kind_of_drift_is_caught(live, contract, change, message):
    changed = copy.deepcopy(live)
    change(changed)
    breaking = check(changed, contract)["breaking"]
    assert len(breaking) == 1 and message in breaking[0]


def test_new_capability_is_counted_as_not_used_yet(live, contract):
    changed = copy.deepcopy(live)
    changed["capabilities"]["POST /api/new"] = {"takes": [], "needs": [], "gives": [], "values": {}}
    result = check(changed, contract)
    assert result["breaking"] == [] and result["not_used_yet"] == ["POST /api/new"]


def test_registry_version_follows_the_code():
    from lexlabs.server import create_app
    app = create_app(lambda: None, ":memory:", [])
    assert registry(app)["version"] == registry()["version"]
    changed = create_app(lambda: None, ":memory:", [])

    @changed.get("/api/extra")
    def extra() -> int:
        return 1
    # The screen's files are served last, so move the new route in front of them.
    changed.openapi_schema = None
    assert registry(changed)["version"] != registry()["version"]
