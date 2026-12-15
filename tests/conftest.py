import copy

import pytest

from mealie_bulk_scan_importer import store

RECIPE = {
    "name": "Lemon Squares", "description": "", "source": "handwritten card", "servings": 12,
    "yield_text": "", "prep_minutes": 15, "cook_minutes": 25, "total_minutes": None,
    "ingredients": [
        {"original_text": "2 c. flour", "quantity": 2, "unit": "cup", "food": "all-purpose flour",
         "note": "", "section": "Crust"},
        {"original_text": "3 eggs, beaten", "quantity": 3, "unit": None, "food": "egg",
         "note": "beaten", "section": "Filling"},
    ],
    "instructions": [{"text": "Press the crust into a pan.", "section": "Crust"},
                     {"text": "Pour on the filling and bake.", "section": "Filling"}],
    "notes": ["Very good!"], "uncertain": [], "incomplete": False, "incomplete_reason": "",
    "missing_part": "none",
}


def make_recipe(**changes) -> dict:
    return {**copy.deepcopy(RECIPE), **changes}


def make_reading(scan_name: str, *recipes: dict, **changes) -> dict:
    return {"page_type": "recipe", "page_note": "", "rotations": [0], "recipes": list(recipes),
            "files": [scan_name], "usage": {"input_tokens": 3000, "output_tokens": 1500},
            "model": "claude-opus-5-5", "cost": 0.042, **changes}


@pytest.fixture(autouse=True)
def private_home(tmp_path_factory, monkeypatch):
    """No test may read or write the real home folder, or use real credentials."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "MEALIE_TOKEN", "MEALIE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def run(tmp_path):
    """An empty folder of scans with the tag already set. Tests add their own scans."""
    folder = tmp_path / "scans"
    folder.mkdir()
    return store.open_run(folder, tag="Grandma Rose", create=True)
