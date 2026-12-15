import pytest
from fake_mealie import FakeMealie

from mealie_bulk_scan_importer.mealie import Catalog, Mealie, MealieError, keys
from mealie_bulk_scan_importer.store import UserError


@pytest.fixture
def fake():
    server = FakeMealie()
    yield server
    server.close()


@pytest.fixture
def client(fake):
    return Mealie(fake.url, fake.token)


@pytest.mark.parametrize("url", ["", "localhost:9000", "ftp://mealie.example", "mealie.example", "http://"])
def test_url_must_be_http_or_https(url):
    with pytest.raises(UserError, match="http"):
        Mealie(url, "token")


def test_token_with_line_break_is_refused():
    with pytest.raises(UserError, match="token"):
        Mealie("http://mealie.example", "abc\ndef")


def test_trailing_slash_is_dropped():
    assert Mealie("https://mealie.example/", "t").url == "https://mealie.example"


def test_call_sends_token_and_returns_json(fake, client):
    assert client.call("GET", "/api/users/self")["username"] == "cook"
    assert fake.requests[0].auth == f"Bearer {fake.token}"


def test_all_asks_for_every_item(fake, client):
    fake.add_tag("Soup")
    assert [t["name"] for t in client.all("/api/organizers/tags")] == ["Soup"]


def test_401_says_the_token_was_rejected(fake):
    bad = Mealie(fake.url, "wrong-token-value")
    with pytest.raises(MealieError, match="token") as caught:
        bad.call("GET", "/api/users/self")
    assert caught.value.status == 401
    assert "rejected" in str(caught.value)
    assert "wrong-token-value" not in str(caught.value)


def test_other_http_errors_have_a_status_and_a_readable_message(fake, client):
    with pytest.raises(MealieError) as caught:
        client.call("GET", "/api/recipes/nothing-here")
    assert caught.value.status == 404
    assert "Recipe not found" in str(caught.value)


def test_error_text_never_contains_the_token(fake, client):
    fake.fail("GET", "/api/users/self", status=500, echo_auth=True)
    with pytest.raises(MealieError) as caught:
        client.call("GET", "/api/users/self")
    assert caught.value.status == 500
    assert fake.token not in str(caught.value)


def test_proxy_login_page_is_a_clear_error(fake, client):
    fake.html_reply = True
    with pytest.raises(MealieError, match="not JSON") as caught:
        client.call("GET", "/api/users/self")
    assert caught.value.status == 200
    assert not caught.value.connection


def test_connection_refused(fake):
    url = fake.url
    fake.close()
    with pytest.raises(MealieError, match="Could not reach") as caught:
        Mealie(url, "t").call("GET", "/api/users/self")
    assert caught.value.connection
    assert caught.value.status is None
    # fixture closes it again: harmless


def test_connection_dropped_mid_call(fake, client):
    fake.fail("GET", "/api/users/self", drop=True)
    with pytest.raises(MealieError) as caught:
        client.call("GET", "/api/users/self")
    assert caught.value.connection


def test_timeout(fake):
    fake.delay = 1.0
    slow = Mealie(fake.url, fake.token)
    slow.timeout = 0.2
    with pytest.raises(MealieError, match="in time") as caught:
        slow.call("GET", "/api/users/self")
    assert caught.value.connection


def test_redirect_to_another_host_is_not_followed():
    target, front = FakeMealie(), FakeMealie()
    try:
        # same machine, but a different host name, so it counts as another host
        front.redirect_to = target.url.replace("127.0.0.1", "localhost")
        client = Mealie(front.url, front.token)
        with pytest.raises(MealieError, match="redirect") as caught:
            client.call("GET", "/api/users/self")
        assert target.requests == []
        assert front.token not in str(caught.value)
    finally:
        target.close()
        front.close()


def test_redirect_on_the_same_host_names_the_right_address(fake, client):
    # for example http to https: following it would turn a POST into a GET
    other = type(fake)()
    try:
        fake.redirect_to = other.url
        with pytest.raises(MealieError, match=other.url):
            client.call("POST", "/api/organizers/tags", {"name": "Rose"})
        assert other.requests == []
    finally:
        other.close()


# ---- foods and units

@pytest.mark.parametrize("spelling", ["Tomato", "tomatoes", "TOMATO", " tomato ", "roma"])
def test_catalog_finds_food_by_any_known_spelling(fake, client, spelling):
    fake.foods.append({"id": "f1", "name": "tomato", "pluralName": "tomatoes", "aliases": [{"name": "roma"}]})
    catalog = Catalog(client, "/api/foods", dry_run=False)
    assert catalog.get(spelling)["id"] == "f1"
    assert catalog.created == []


@pytest.mark.parametrize("spelling", ["tbsp.", "Tbsp", "tablespoons", "tablespoon", "Tbsps"])
def test_catalog_finds_unit_by_abbreviation_and_plural(fake, client, spelling):
    fake.units.append({"id": "u1", "name": "tablespoon", "pluralName": "tablespoons", "abbreviation": "tbsp"})
    assert Catalog(client, "/api/units", dry_run=False).get(spelling)["id"] == "u1"


def test_catalog_creates_missing_item_once(fake, client):
    catalog = Catalog(client, "/api/foods", dry_run=False)
    first, second = catalog.get("Saffron"), catalog.get("saffron")
    assert first["id"] == second["id"]
    assert catalog.created == ["Saffron"]
    assert len(fake.calls("POST", "/api/foods")) == 1


def test_catalog_dry_run_writes_nothing(fake, client):
    catalog = Catalog(client, "/api/foods", dry_run=True)
    assert catalog.get("Saffron")["name"] == "Saffron"
    assert catalog.created == ["Saffron"]
    assert fake.writes() == []


def test_catalog_ignores_empty_names(fake, client):
    catalog = Catalog(client, "/api/units", dry_run=False)
    assert catalog.get(None) is None
    assert catalog.get("  ") is None


def test_keys_cover_simple_plurals():
    assert {"berry", "berries"} <= keys("berries")
    assert "tomato" in keys("tomatoes")
