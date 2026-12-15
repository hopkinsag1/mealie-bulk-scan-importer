import pytest
from conftest import make_reading, make_recipe

from mealie_bulk_scan_importer import store
from mealie_bulk_scan_importer.store import APPROVED, PENDING, SKIPPED, UploadRecord, UserError, open_run


def test_new_folder_needs_a_tag(tmp_path):
    with pytest.raises(UserError, match="--tag"):
        open_run(tmp_path, create=True)
    assert not (tmp_path / store.WORK_DIR).exists()


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_tag_is_refused(tmp_path, blank):
    with pytest.raises(UserError, match="empty"):
        open_run(tmp_path, tag=blank, create=True)


def test_review_and_upload_do_not_create_a_run(tmp_path):
    with pytest.raises(UserError, match="Run extract first"):
        open_run(tmp_path, tag="X")


def test_tag_is_remembered_and_names_the_cookbook(tmp_path):
    open_run(tmp_path, tag=" Grandma Rose ", create=True)
    run = open_run(tmp_path)
    assert (run.tag, run.cookbook) == ("Grandma Rose", "Grandma Rose")


def test_cookbook_can_have_its_own_name(tmp_path):
    assert open_run(tmp_path, tag="Rose", cookbook="Rose's Kitchen", create=True).cookbook == "Rose's Kitchen"


def test_changing_the_tag_or_cookbook_stops(tmp_path):
    open_run(tmp_path, tag="Rose", create=True)
    with pytest.raises(UserError, match="already uses the tag"):
        open_run(tmp_path, tag="Lily", create=True)
    with pytest.raises(UserError, match="already uses the cookbook"):
        open_run(tmp_path, cookbook="Lily")


def test_scans_sort_naturally_and_ignore_other_files(run):
    for name in ("Card 10.jpg", "Card 2.PNG", "Card.jpg", "2 cards.jpg", "notes.txt", ".hidden.jpg"):
        (run.folder / name).touch()
    assert [p.name for p in run.scans()] == ["2 cards.jpg", "Card.jpg", "Card 2.PNG", "Card 10.jpg"]


def test_same_name_different_type_do_not_collide(run):
    for name in ("card.jpg", "card.png"):
        (run.folder / name).touch()
        run.save_reading(name, make_reading(name, make_recipe(name=name)))
    assert run.reading("card.jpg")["recipes"][0]["name"] == "card.jpg"
    assert run.reading("card.png")["recipes"][0]["name"] == "card.png"
    with pytest.raises(UserError, match="full file name"):
        run.find_scan("card")
    assert run.find_scan("card.png").name == "card.png"


def test_review_starts_pending_and_keeps_the_original(run):
    run.save_reading("a.jpg", make_reading("a.jpg", make_recipe(), make_recipe(name="Second")))
    assert [e["status"] for e in run.review("a.jpg")] == [PENDING, PENDING]

    edited = make_recipe(name="Lemon Bars")
    edited["ingredients"][0]["quantity"] = 2.5
    entry = run.save_review("a.jpg", 0, recipe=edited, status=APPROVED)
    assert entry["edited"] and entry["status"] == APPROVED
    assert entry["recipe"]["ingredients"][0]["quantity"] == 2.5
    assert run.reading("a.jpg")["recipes"][0]["name"] == "Lemon Squares"
    assert run.review("a.jpg")[1] == {"status": PENDING, "recipe": make_recipe(name="Second"), "edited": False}

    run.save_review("a.jpg", 0, status=SKIPPED)  # a status change keeps the edits
    assert run.review("a.jpg")[0]["recipe"]["name"] == "Lemon Bars"
    assert run.save_review("a.jpg", 0, reset=True) == {"status": PENDING, "recipe": make_recipe(), "edited": False}


def test_review_rejects_bad_input(run):
    run.save_reading("a.jpg", make_reading("a.jpg", make_recipe()))
    for bad in (dict(idx=1, status=APPROVED), dict(idx=-1, status=APPROVED), dict(idx=0, status="yes"),
                dict(idx=0, recipe=make_recipe(name=" ")), dict(idx=0, recipe=["x"])):
        with pytest.raises(UserError):
            run.save_review("a.jpg", **bad)
    assert not run.has_review("a.jpg")


def test_clean_recipe_drops_empty_rows_and_keeps_flags():
    original = make_recipe(uncertain=["2 or 3 cups"], incomplete=True)
    data = make_recipe(servings=float("nan"), notes=["", " keep "], surprise="x")
    data["ingredients"] += [{"food": " ", "quantity": None}, {"food": "salt"}]
    data["instructions"].append({"text": "  "})
    data["ingredients"][0]["quantity"] = "2"
    cleaned = store.clean_recipe(data, original)
    assert cleaned["servings"] is None
    assert cleaned["notes"] == ["keep"]
    assert [i["food"] for i in cleaned["ingredients"]] == ["all-purpose flour", "egg", "salt"]
    assert cleaned["ingredients"][0]["quantity"] is None
    assert len(cleaned["instructions"]) == 2
    assert cleaned["uncertain"] == ["2 or 3 cups"] and cleaned["incomplete"] is True
    assert "surprise" not in cleaned


def test_upload_record_is_per_mealie_and_shares_ids_between_folders(run, tmp_path):
    record = UploadRecord(run, "https://Mealie.example.com/")
    record.put("a.jpg", 0, id="r1", slug="lemon", name="Lemon", status="created")
    record.put("a.jpg", 0, id="r1", slug="lemon", name="Lemon", status="done")
    assert record.get("a.jpg", 0)["status"] == "done"
    assert len(record.for_scan("a.jpg")) == 1 and record.for_scan("b.jpg") == []
    assert store.uploaded_anywhere(run, "a.jpg") and not store.uploaded_anywhere(run, "b.jpg")

    other_folder = tmp_path / "other"
    other_folder.mkdir()
    other = open_run(other_folder, tag="Rose", create=True)
    assert UploadRecord(other, "https://mealie.example.com").known_ids() == {"r1"}
    assert UploadRecord(run, "https://test.example.com").get("a.jpg", 0) is None
    assert UploadRecord(other, "https://test.example.com").known_ids() == set()
