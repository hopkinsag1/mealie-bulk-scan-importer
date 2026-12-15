import os
import shutil
from pathlib import Path

import pytest
from conftest import make_reading, make_recipe
from fake_mealie import FakeMealie

from mealie_bulk_scan_importer import store
from mealie_bulk_scan_importer.mealie import Mealie
from mealie_bulk_scan_importer.upload import upload

TAG = "Grandma Rose"


@pytest.fixture
def fake():
    server = FakeMealie()
    yield server
    server.close()


@pytest.fixture
def mealie(fake):
    return Mealie(fake.url, fake.token)


@pytest.fixture
def said():
    return []


def add_scan(run, name, *recipes, status="approved", page=True, **reading):
    (run.folder / name).write_bytes(b"scan")
    run.save_reading(name, make_reading(name, *recipes, **reading))
    if page:
        run.page_path(name).parent.mkdir(parents=True, exist_ok=True)
        run.page_path(name).write_bytes(b"\xff\xd8 jpeg bytes")
    if status:
        for i in range(len(recipes)):
            run.save_review(name, i, status=status)


def go(run, mealie, said, **kw):
    return upload(run, mealie, say=said.append, **kw)


def snapshot(*roots):
    seen = {}
    for root in roots:
        for path in sorted(Path(root).rglob("*")):
            if path.is_file():
                seen[str(path)] = path.read_bytes()
    return seen


def state_dir():
    return Path(os.environ["XDG_STATE_HOME"])


def recipe_posts(fake):
    return fake.calls("POST", "/api/recipes")


# ---- what is sent

def test_only_approved_recipes_are_sent(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Approved One"))
    add_scan(run, "b.jpg", make_recipe(name="Still Pending"), status=None)
    add_scan(run, "c.jpg", make_recipe(name="Skipped One"), status="skipped")
    add_scan(run, "d.jpg", make_recipe(name="Not A Recipe"), page_type="notes")
    add_scan(run, "e.jpg", make_recipe(name="Broken"), error="boom")
    (run.folder / "f.jpg").write_bytes(b"never read")
    result = go(run, mealie, said)
    assert [r["name"] for r in fake.recipes] == ["Approved One"]
    assert (result.added, result.pending, result.skipped, result.failed) == (1, 1, 1, 0)
    assert "waiting for review" in "\n".join(said)


def test_only_limits_the_scans(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="One"))
    add_scan(run, "b.jpg", make_recipe(name="Two"))
    go(run, mealie, said, only=["b"])
    assert [r["name"] for r in fake.recipes] == ["Two"]


def test_the_persons_edits_are_what_gets_sent(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Lemon Squares"))
    edited = make_recipe(name="Better Lemon Squares", servings=None)
    edited["ingredients"] = edited["ingredients"][:1]
    run.save_review("a.jpg", 0, recipe=edited)
    go(run, mealie, said)
    sent = fake.calls("PATCH")[0].body
    assert fake.recipes[0]["name"] == "Better Lemon Squares"
    assert len(sent["recipeIngredient"]) == 1
    assert sent["recipeServings"] == 0


def test_patch_shape(run, fake, mealie, said):
    ingredients = [{"original_text": "x", "quantity": None, "unit": None, "food": "salt", "note": "", "section": s}
                   for s in ("Crust", "Crust", "Top", None)]
    steps = [{"text": t, "section": s} for t, s in (("a", "Crust"), ("b", "Crust"), ("c", None))]
    add_scan(run, "a.jpg", make_recipe(ingredients=ingredients, instructions=steps), files=["a.jpg", "a2.jpg"])
    go(run, mealie, said)
    sent = fake.calls("PATCH")[0].body
    assert [i["title"] for i in sent["recipeIngredient"]] == ["Crust", None, "Top", None]
    assert [i["quantity"] for i in sent["recipeIngredient"]] == [0, 0, 0, 0]
    assert [s["title"] for s in sent["recipeInstructions"]] == ["Crust", "", ""]
    assert sent["tags"] == [{"id": fake.tags[0]["id"], "name": TAG, "slug": "grandma-rose"}]
    assert sent["extras"] == {"scan_file": "a.jpg"}
    assert fake.recipes[0]["image"] == b"\xff\xd8 jpeg bytes"


def test_missing_page_copy_is_noted_not_fatal(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(), page=False)
    result = go(run, mealie, said)
    assert result.added == 1
    assert fake.calls("PUT") == []
    assert "no page copy" in "\n".join(said)


def test_nothing_approved_writes_nothing(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(), status=None)
    result = go(run, mealie, said)
    assert fake.requests == []
    assert result.pending == 1 and result.added == 0
    assert "review" in said[0] and "Nothing was sent" in said[0]


def test_order_of_calls(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    writes = [(r.method, r.path) for r in fake.writes()]
    assert fake.requests[0].path == "/api/users/self"
    assert writes[0] == ("POST", "/api/organizers/tags")
    assert writes[1] == ("POST", "/api/households/cookbooks")
    assert ("POST", "/api/recipes") in writes[2:]
    assert all(r.auth == f"Bearer {fake.token}" for r in fake.requests)


# ---- dry run

def test_dry_run_sends_only_gets_and_leaves_the_disk_alone(run, fake, mealie, said, tmp_path):
    add_scan(run, "a.jpg", make_recipe(name="Dry One"))
    before = snapshot(run.folder, state_dir())
    result = go(run, mealie, said, dry_run=True)
    assert fake.writes() == []
    assert snapshot(run.folder, state_dir()) == before
    assert result.added == 1
    text = "\n".join(said)
    assert "would be created" in text and "would add" in text
    assert "new foods would be created" in text and "new units would be created" in text
    assert fake.recipes == [] and fake.tags == [] and fake.cookbooks == []


def test_dry_run_reports_a_taken_cookbook_name(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    fake.add_cookbook(TAG, 'tags.id IN ["some-other-tag"]')
    with pytest.raises(store.UserError, match="another cookbook name"):
        go(run, mealie, said, dry_run=True)
    assert fake.writes() == []


def test_dry_run_with_a_new_tag_can_reuse_a_cookbook_that_names_it(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    fake.add_cookbook(TAG, f'tags.name IN ["{TAG}"]')
    go(run, mealie, said, dry_run=True)
    assert "already in Mealie" in "\n".join(said)


def test_dry_run_with_a_new_tag_and_a_cookbook_filtering_by_id_is_taken(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    fake.add_cookbook(TAG, 'tags.id IN ["abc"]')
    with pytest.raises(store.UserError):
        go(run, mealie, said, dry_run=True)


# ---- tag and cookbook

def test_tag_is_created(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    assert [t["name"] for t in fake.tags] == [TAG]


def test_existing_tag_is_reused_ignoring_case(run, fake, mealie, said):
    existing = fake.add_tag("grandma ROSE")
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    assert fake.calls("POST", "/api/organizers/tags") == []
    assert fake.recipes[0]["tags"][0]["id"] == existing["id"]


def test_cookbook_is_created_private_and_filtered_by_tag_id(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    body = fake.calls("POST", "/api/households/cookbooks")[0].body
    assert body["name"] == TAG and body["public"] is False
    assert body["queryFilterString"] == f'tags.id IN ["{fake.tags[0]["id"]}"]'
    assert f"{fake.url}/g/family/cookbooks/grandma-rose" in said[-1]


@pytest.mark.parametrize("query", [
    'tags.id IN ["{id}"]',
    'tags.id in ["{id}"]',
    '  tags.id   IN   [  "{id}"  ]  ',
    '(tags.id IN ["{id}"])',
    'tags.id CONTAINS ALL ["{id}"]',
    'tags.id contains  all ["{id}"]',
    'tags.id = "{id}"',
    'tags.id="{id}"',
    "tags.id IN ['{id}']",
    'tags.name IN ["{name}"]',
    'tags.name CONTAINS ALL ["{name}"]',
    'tags.name = "{name}"',
    '(tags.name = "{name}")',
])
def test_cookbook_with_an_equivalent_filter_is_reused(run, fake, mealie, said, query):
    tag = fake.add_tag(TAG)
    book = fake.add_cookbook(TAG.upper(), query.format(id=tag["id"], name=TAG.lower()))
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    assert fake.calls("POST", "/api/households/cookbooks") == []
    assert fake.cookbooks == [book]
    assert f"/g/family/cookbooks/{book['slug']}" in said[-1]


@pytest.mark.parametrize("query", [
    "",
    'tags.id IN ["other-tag"]',
    'tags.id IN ["{id}", "other-tag"]',
    'tags.id IN ["{id}"] AND categories.id IN ["x"]',
    '(tags.id IN ["{id}"]) OR (tags.id IN ["other"])',
    'tags.id NOT IN ["{id}"]',
    'tags.id IN ["{id}"',
    'categories.name = "{name}"',
    'tags.slug = "grandma-rose"',
])
def test_cookbook_name_taken_stops_before_anything_is_created(run, fake, mealie, said, query):
    tag = fake.add_tag(TAG)
    fake.add_cookbook(TAG, query.format(id=tag["id"], name=TAG))
    before = list(fake.cookbooks)
    add_scan(run, "a.jpg", make_recipe())
    with pytest.raises(store.UserError, match="another cookbook name") as caught:
        go(run, mealie, said)
    assert "run.json" in str(caught.value)
    assert fake.writes() == []
    assert fake.cookbooks == before


def test_name_taken_is_found_before_a_new_tag_is_created(run, fake, mealie, said):
    fake.add_cookbook(TAG, 'tags.id IN ["x"]')
    add_scan(run, "a.jpg", make_recipe())
    with pytest.raises(store.UserError):
        go(run, mealie, said)
    assert fake.tags == [] and fake.writes() == []


def test_another_households_cookbook_is_ignored(run, fake, mealie, said):
    fake.add_cookbook(TAG, 'tags.id IN ["not-ours"]', household_id="someone-else")
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    assert len(fake.calls("POST", "/api/households/cookbooks")) == 1
    assert len(fake.cookbooks) == 2


# ---- resuming

def break_then_resume(run, fake, mealie, said, method, pattern, **kw):
    add_scan(run, "a.jpg", make_recipe(name="Resumable"))
    fake.fail(method, pattern, **kw)
    first = go(run, mealie, said)
    assert first.failed == 1 and first.added == 0
    saved = store.UploadRecord(run, mealie.url).get("a.jpg", 0)
    assert saved["status"] == "created"
    second = go(run, mealie, said)
    return first, second


@pytest.mark.parametrize("method, pattern, kw", [
    ("PATCH", r"/api/recipes/[^/]+", {}),  # fails right after the POST
    ("PUT", r"/api/recipes/[^/]+/image", {}),  # fails after the PATCH, at the picture
    ("GET", r"/api/recipes/[^/]+", {"skip": 1}),  # fails reading it back, after the picture
])
def test_interrupted_upload_is_finished_without_a_duplicate(run, fake, mealie, said, method, pattern, kw):
    _, second = break_then_resume(run, fake, mealie, said, method, pattern, **kw)
    assert (second.resumed, second.added, second.failed) == (1, 0, 0)
    assert len(recipe_posts(fake)) == 1
    assert len(fake.recipes) == 1
    done = fake.recipes[0]
    assert len(done["recipeIngredient"]) == 2 and done["image"] and done["tags"]
    assert store.UploadRecord(run, mealie.url).get("a.jpg", 0)["status"] == "done"


def test_a_dropped_connection_stops_the_run_and_the_next_run_continues(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="One"))
    add_scan(run, "b.jpg", make_recipe(name="Two"))
    fake.fail("PATCH", r"/api/recipes/[^/]+", drop=True)
    with pytest.raises(store.UserError, match="Run upload again to continue") as caught:
        go(run, mealie, said)
    assert "One" in str(caught.value)
    assert len(recipe_posts(fake)) == 1  # the second recipe was never started
    result = go(run, mealie, said)
    assert (result.resumed, result.added) == (1, 1)
    assert len(fake.recipes) == 2 and len(recipe_posts(fake)) == 2


def test_one_failure_does_not_stop_the_others(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="One"))
    add_scan(run, "b.jpg", make_recipe(name="Two"))
    fake.fail("PATCH", r"/api/recipes/[^/]+")
    result = go(run, mealie, said)
    assert (result.added, result.failed) == (1, 1)
    assert "FAILED" in "\n".join(said)


def test_a_403_stops_the_run(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="One"))
    add_scan(run, "b.jpg", make_recipe(name="Two"))
    fake.fail("PATCH", r"/api/recipes/[^/]+", status=403)
    with pytest.raises(store.UserError, match="continue where it stopped"):
        go(run, mealie, said)
    assert len(recipe_posts(fake)) == 1


def test_an_unfinished_recipe_deleted_in_mealie_is_created_again(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Resumable"))
    fake.fail("PATCH", r"/api/recipes/[^/]+")
    go(run, mealie, said)
    fake.delete_recipe("resumable")
    result = go(run, mealie, said)
    assert (result.resumed, result.failed) == (1, 0)
    assert len(recipe_posts(fake)) == 2
    assert len(fake.recipes) == 1 and fake.recipes[0]["recipeIngredient"]
    assert store.UploadRecord(run, mealie.url).get("a.jpg", 0)["id"] == fake.recipes[0]["id"]


def test_a_renamed_unfinished_recipe_is_found_by_id(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Resumable"))
    fake.fail("PATCH", r"/api/recipes/[^/]+")
    go(run, mealie, said)
    fake.rename_recipe("resumable", "My Own Name", "my-own-name")
    result = go(run, mealie, said)
    assert (result.resumed, result.failed) == (1, 0)
    assert len(recipe_posts(fake)) == 1
    assert fake.recipes[0]["name"] == "My Own Name" and fake.recipes[0]["recipeIngredient"]
    assert store.UploadRecord(run, mealie.url).get("a.jpg", 0)["slug"] == "my-own-name"


def test_a_second_run_changes_nothing(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    before = snapshot(run.folder, state_dir())
    count = len(fake.requests)
    result = go(run, mealie, said)
    assert (result.added, result.already) == (0, 1)
    assert all(not r.write for r in fake.requests[count:])
    assert snapshot(run.folder, state_dir()) == before


def test_done_recipes_stay_done_even_if_deleted_in_mealie(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    go(run, mealie, said)
    fake.delete_recipe("lemon-squares")
    go(run, mealie, said)
    assert fake.recipes == [] and len(recipe_posts(fake)) == 1


# ---- duplicates

def test_hand_made_recipe_with_a_similar_name_is_a_duplicate(run, fake, mealie, said):
    fake.add_recipe("Lemon Square")
    add_scan(run, "a.jpg", make_recipe(name="Lemon Squares"))
    result = go(run, mealie, said)
    assert result.duplicates == 1 and result.added == 0
    assert recipe_posts(fake) == []
    text = "\n".join(said)
    assert "'Lemon Square'" in text and "--allow-duplicates" in text


def test_allow_duplicates_turns_the_check_off(run, fake, mealie, said):
    fake.add_recipe("Lemon Squares")
    add_scan(run, "a.jpg", make_recipe(name="Lemon Squares"))
    result = go(run, mealie, said, allow_duplicates=True)
    assert result.added == 1 and result.duplicates == 0


def test_a_different_name_is_not_a_duplicate(run, fake, mealie, said):
    fake.add_recipe("Banana Bread")
    add_scan(run, "a.jpg", make_recipe(name="Lemon Squares"))
    assert go(run, mealie, said).added == 1


def test_this_tools_recipe_from_another_folder_is_not_a_duplicate(run, fake, mealie, said, tmp_path):
    add_scan(run, "a.jpg", make_recipe(name="Lemon Squares"))
    go(run, mealie, said)
    other = tmp_path / "second"
    other.mkdir()
    run2 = store.open_run(other, tag=TAG, create=True)
    add_scan(run2, "a.jpg", make_recipe(name="Lemon Squares"))
    result = go(run2, mealie, said)
    assert (result.added, result.duplicates) == (1, 0)
    assert len(fake.recipes) == 2


def test_two_cards_with_the_same_name_in_one_run_both_go_in(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Meatloaf"))
    add_scan(run, "b.jpg", make_recipe(name="Meatloaf"))
    assert go(run, mealie, said).added == 2


# ---- foods and units

def test_foods_and_units_match_plurals_and_abbreviations(run, fake, mealie, said):
    fake.foods.append({"id": "f1", "name": "tomato", "pluralName": "tomatoes", "aliases": []})
    fake.units.append({"id": "u1", "name": "tablespoon", "pluralName": "tablespoons", "abbreviation": "tbsp",
                       "aliases": []})
    ingredients = [
        {"original_text": "2 tbsp. tomatoes", "quantity": 2, "unit": "tbsp.", "food": "Tomatoes", "note": "",
         "section": None},
        {"original_text": "1 pinch saffron", "quantity": 1, "unit": "pinch", "food": "saffron", "note": "",
         "section": None},
    ]
    add_scan(run, "a.jpg", make_recipe(ingredients=ingredients))
    go(run, mealie, said)
    sent = fake.calls("PATCH")[0].body["recipeIngredient"]
    assert sent[0]["food"]["id"] == "f1" and sent[0]["unit"]["id"] == "u1"
    assert [f["name"] for f in fake.foods] == ["tomato", "saffron"]
    assert [u["name"] for u in fake.units] == ["tablespoon", "pinch"]
    assert "1 new foods created: saffron" in "\n".join(said)
    assert "1 new units created: pinch" in "\n".join(said)


# ---- trouble

def test_a_rejected_token_is_a_clear_error(run, fake, said):
    add_scan(run, "a.jpg", make_recipe())
    with pytest.raises(store.UserError, match="rejected the API token") as caught:
        go(run, Mealie(fake.url, "not-the-token-1234"), said)
    assert "not-the-token-1234" not in str(caught.value)
    assert fake.writes() == []


def test_a_proxy_login_page_is_a_clear_error(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe())
    fake.html_reply = True
    with pytest.raises(store.UserError, match="not JSON"):
        go(run, mealie, said)
    assert fake.writes() == []


def test_a_redirect_to_another_host_is_not_followed(run, fake, said):
    target = FakeMealie()
    try:
        fake.redirect_to = target.url.replace("127.0.0.1", "localhost")
        add_scan(run, "a.jpg", make_recipe())
        with pytest.raises(store.UserError, match="redirect"):
            go(run, Mealie(fake.url, fake.token), said)
        assert target.requests == []
    finally:
        target.close()


def test_the_token_never_appears_in_output(run, fake, mealie, said, capsys):
    add_scan(run, "a.jpg", make_recipe(name="One"))
    add_scan(run, "b.jpg", make_recipe(name="Two"))
    fake.fail("PATCH", r"/api/recipes/[^/]+", echo_auth=True)
    fake.fail("PUT", r"/api/recipes/[^/]+/image", status=403, echo_auth=True)
    messages = []
    try:
        go(run, mealie, said)
    except store.UserError as exc:
        messages.append(str(exc))
    go(run, mealie, said)
    shown = "\n".join(said + messages) + capsys.readouterr().out
    assert "FAILED" in shown
    assert fake.token not in shown
    assert fake.token not in (run.work / "uploads.json").read_text(encoding="utf-8")


# ---- the moment a recipe is created

def test_the_recipe_is_known_even_when_the_first_look_at_it_fails(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Resumable"))
    fake.fail("GET", r"/api/recipes/[^/]+", drop=True)  # created, then the connection drops before its id is known
    with pytest.raises(store.UserError, match="continue where it stopped"):
        go(run, mealie, said)
    saved = store.UploadRecord(run, mealie.url).get("a.jpg", 0)
    assert saved["status"] == "created" and saved["slug"] and saved["id"] is None
    assert go(run, mealie, said).resumed == 1
    assert len(fake.recipes) == 1 and len(recipe_posts(fake)) == 1
    assert store.UploadRecord(run, mealie.url).known_ids() == {fake.recipes[0]["id"]}


def test_a_lost_answer_to_create_is_reported_not_passed_over(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Maybe Made"))
    fake.fail("POST", r"/api/recipes", drop=True)
    with pytest.raises(store.UserError):
        go(run, mealie, said)
    assert not store.uploaded_anywhere(run, "a.jpg")

    empty = fake.add_recipe("Maybe Made")  # Mealie made it, but the answer was lost
    result = go(run, mealie, said)
    assert (result.failed, result.duplicates, result.added) == (1, 0, 0)
    assert any("CHECK" in line and "delete it in Mealie" in line for line in said)

    fake.delete_recipe(empty["slug"])
    assert go(run, mealie, said).added == 1
    assert len(fake.recipes) == 1


def test_a_lost_create_that_never_happened_is_simply_sent_again(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Never Made"))
    fake.fail("POST", r"/api/recipes", drop=True)
    with pytest.raises(store.UserError):
        go(run, mealie, said)
    assert go(run, mealie, said).added == 1
    assert len(fake.recipes) == 1


def test_deleting_the_work_folder_does_not_lead_to_duplicates(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Only Once"))
    assert go(run, mealie, said).added == 1
    shutil.rmtree(run.work)

    again = store.open_run(run.folder, tag=TAG, create=True)
    add_scan(again, "a.jpg", make_recipe(name="Only Once"))
    result = go(again, mealie, said)
    assert (result.added, result.duplicates) == (0, 1)
    assert len(fake.recipes) == 1


def test_two_cards_with_the_same_title_are_both_uploaded(run, fake, mealie, said):
    add_scan(run, "a.jpg", make_recipe(name="Lemon Squares"))
    add_scan(run, "b.jpg", make_recipe(name="Lemon Squares"))
    result = go(run, mealie, said)
    assert (result.added, result.failed, result.duplicates) == (2, 0, 0)
    assert sorted(r["name"] for r in fake.recipes) == ["Lemon Squares", "Lemon Squares (1)"]
    assert any("named this one 'Lemon Squares (1)'" in line for line in said)
