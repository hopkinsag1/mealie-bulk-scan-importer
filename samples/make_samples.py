"""Draw the made-up recipe scans and write samples/expected.json.

Run from anywhere:  uv run samples/make_samples.py
Uses Pillow only. The same seed gives the same bytes on every run.
Every name, recipe and line of text here is invented.
"""

import json
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
SCAN_DIR = HERE / "scans"
FONT_DIR = HERE / "fonts"
HAND_FONT = FONT_DIR / "Caveat-Variable.ttf"
TYPE_FONT = FONT_DIR / "CourierPrime-Regular.ttf"

SEED = 20261215
PAGE_W, PAGE_H = 1050, 1400
MARGIN = 84
TEXT_W = PAGE_W - 2 * MARGIN
BED = (232, 231, 226)
PAPER = (245, 241, 230)
INK = (36, 32, 40)
BLUE_INK = (30, 48, 110)
STAIN = (168, 126, 74, 235)

STYLES = {
    "typed": {"font": TYPE_FONT, "title": 46, "heading": 30, "body": 28, "line": 38, "gap": 14},
    "hand": {"font": HAND_FONT, "title": 80, "heading": 54, "body": 46, "line": 50, "gap": 12},
}

# ---------------------------------------------------------------- data
# Every recipe here is invented for the made-up "Grandma Rose" collection.

RECIPES = {
    "lemon": {
        "name": "Lemon Squares",
        "makes": "16 squares",
        "ingredients": [
            {"section": "Crust", "amount": "1", "unit": "cup", "food": "flour"},
            {"section": "Crust", "amount": "1/2", "unit": "cup", "food": "powdered sugar"},
            {"section": "Crust", "amount": "1/2", "unit": "cup", "food": "cold butter, cubed"},
            {"section": "Filling", "amount": "2", "unit": None, "food": "eggs"},
            {"section": "Filling", "amount": "1", "unit": "cup", "food": "white sugar"},
            {"section": "Filling", "amount": "2", "unit": "tbsp", "food": "flour"},
            {"section": "Filling", "amount": "1/3", "unit": "cup", "food": "lemon juice"},
            {"section": "Filling", "amount": "1", "unit": "tsp", "food": "lemon zest"},
        ],
        "steps": [
            "Heat the oven to 175 C (350 F). Line a square pan with paper.",
            "Mix the crust ingredients until crumbly. Press into the pan.",
            "Bake the crust for 15 minutes.",
            "Whisk the eggs and white sugar together.",
            "Add the flour, lemon juice and zest. Mix well.",
            "Pour the filling over the warm crust.",
            "Bake for 20 minutes, until set.",
            "Cool, then cut into 16 squares.",
        ],
    },
    "bean": {
        "name": "Bean Soup",
        "ingredients": [
            {"amount": "1", "unit": "cup", "food": "dried white beans"},
            {"amount": "1", "unit": None, "food": "onion"},
            {"amount": "2", "unit": None, "food": "carrots"},
            {"amount": "1", "unit": "stalk", "food": "celery"},
            {"amount": "6", "unit": "cups", "food": "water"},
            {"amount": "2", "unit": "cloves", "food": "garlic"},
            {"amount": "1", "unit": None, "food": "bay leaf"},
            {"amount": None, "unit": None, "food": "salt", "note": "to taste"},
        ],
        "steps": [
            "Soak the beans overnight in cold water.",
            "Drain the beans and put them in a big pot with the fresh water.",
            "Chop the onion, carrots and celery and add them to the pot.",
            "Add the bay leaf and simmer for 1 hour, until the beans are soft.",
            "Add the garlic and salt. Taste it and serve hot.",
        ],
    },
    "apple": {
        "name": "Apple Cake",
        "ingredients": [
            {"amount": "2", "unit": "cups", "food": "flour"},
            {"amount": "1", "unit": "tsp", "food": "baking powder"},
            {"amount": "1", "unit": "cup", "food": "sugar"},
            {"amount": "1/2", "unit": "cup", "food": "vegetable oil"},
            {"amount": "2", "unit": None, "food": "eggs"},
            {"amount": "3", "unit": None, "food": "apples, peeled and sliced"},
            {"amount": "1", "unit": "tsp", "food": "cinnamon"},
        ],
        "steps": [
            "Heat the oven to 180 C. Grease a 23 cm round pan. Beat the oil, sugar and eggs until smooth.",
            "Stir in the flour, baking powder and cinnamon.",
            "Fold in the apple slices.",
            "Pour into the pan and bake for 50 minutes.",
        ],
        # The card splits step 1 across the two scans.
        "split_front": "Heat the oven to 180 C. Grease a 23 cm round pan. Beat the oil, sugar and eggs until",
        "split_back": "smooth.",
    },
    "corn": {
        "name": "Corn Bread",
        "ingredients": [
            {"amount": "1", "unit": "cup", "food": "cornmeal"},
            {"amount": "1", "unit": "cup", "food": "flour"},
            {"amount": "2", "unit": "tsp", "food": "baking powder"},
            {"amount": "1", "unit": "cup", "food": "milk"},
            {"amount": "1", "unit": None, "food": "egg"},
            {"amount": "2", "unit": "tbsp", "food": "honey"},
        ],
        "steps": [
            "Heat the oven to 200 C and grease a 20 cm square pan.",
            "Mix the dry ingredients in a large bowl.",
            "Stir in the milk, egg and honey. Pour into the pan and bake for 25 minutes.",
        ],
    },
    "cucumber": {
        "name": "Cucumber Salad",
        "ingredients": [
            {"amount": "2", "unit": None, "food": "cucumbers"},
            {"amount": "1", "unit": "small", "food": "red onion"},
            {"amount": "1/4", "unit": "cup", "food": "vinegar"},
            {"amount": "2", "unit": "tbsp", "food": "sugar"},
            {"amount": "1", "unit": "tsp", "food": "dill, chopped"},
        ],
        "steps": [
            "Slice the cucumbers and onion thin.",
            "Stir the vinegar and sugar together, pour over, and chill for 1 hour.",
        ],
    },
    "slaw": {
        "name": "Carrot Slaw",
        "ingredients": [
            {"amount": "4", "unit": None, "food": "carrots"},
            {"amount": "1/2", "unit": "head", "food": "cabbage"},
            {"amount": "1/3", "unit": "cup", "food": "mayonnaise"},
            {"amount": "1", "unit": "tbsp", "food": "lemon juice"},
        ],
        "steps": [
            "Grate the carrots and shred the cabbage.",
            "Mix the mayonnaise and lemon juice.",
            "Stir everything together and serve cold.",
        ],
    },
    "oatmeal": {
        "name": "Oatmeal Cookies",
        "ingredients": [
            {"amount": "1", "unit": "cup", "food": "butter, softened"},
            {"amount": "1", "unit": "cup", "food": "brown sugar"},
            {"amount": "2", "unit": None, "food": "eggs"},
            {"amount": "1", "unit": "tsp", "food": "vanilla"},
            {"amount": "1", "unit": "cup", "food": "flour"},
            {"amount": "1", "unit": "tsp", "food": "baking soda"},
            # The stain hides part of this amount. It could also read as 1.
            {"amount": "4", "unit": "cups", "food": "rolled oats", "doubtful": True, "could_read_as": ["1"]},
        ],
        "steps": [
            "Heat the oven to 180 C.",
            "Cream the butter and brown sugar. Beat in the eggs and vanilla.",
            "Add the flour and baking soda and mix well.",
            "Stir in the oats, drop spoonfuls on a tray and bake for 11 minutes.",
        ],
    },
}

SHOPPING_ITEMS = ["milk", "eggs, one dozen", "lemons", "carrots", "cabbage", "rolled oats", "apples", "bread"]
BEAN_NOTE = ["Very good!", "Add more garlic"]

for _key in ("apple",):
    _r = RECIPES[_key]
    assert _r["split_front"] + " " + _r["split_back"] == _r["steps"][0]


# ---------------------------------------------------------------- drawing

def ingredient_text(ing):
    text = " ".join(part for part in (ing["amount"], ing["unit"], ing["food"]) if part)
    if ing.get("note"):
        text += " " + ing["note"]
    return text


class Writer:
    """Draws text in a typed or handwritten style. Keeps the anchor of every line."""

    def __init__(self, draw, style, seed):
        self.draw = draw
        self.style = style
        self.cfg = STYLES[style]
        self.rng = random.Random(seed)
        self.anchors = []
        self._fonts = {}

    def font(self, size):
        if size not in self._fonts:
            self._fonts[size] = ImageFont.truetype(str(self.cfg["font"]), size)
        return self._fonts[size]

    def text(self, s, x, y, size, fill=INK):
        f = self.font(size)
        if self.style == "hand":
            # Each letter sits a pixel or two off the baseline, like pen strokes.
            for i, ch in enumerate(s):
                if ch != " ":
                    pos = (round(x + f.getlength(s[:i])), y + self.rng.randint(-2, 2))
                    self.draw.text(pos, ch, font=f, fill=fill)
        else:
            self.draw.text((x, y), s, font=f, fill=fill)
        self.anchors.append((s, x, y, size))

    def wrap(self, s, size, width):
        f = self.font(size)
        lines, cur = [], ""
        for word in s.split():
            trial = f"{cur} {word}" if cur else word
            if f.getlength(trial) <= width:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        return lines

    def para(self, s, x, y, width, size, line_h):
        for line in self.wrap(s, size, width):
            self.text(line, x, y, size)
            y += line_h
        return y


def compose(w, x, y, width, blocks):
    c = w.cfg
    for block in blocks:
        kind = block[0]
        if kind == "gap":
            y += block[1]
        elif kind == "title":
            y = w.para(block[1], x, y, width, c["title"], int(c["title"] * 1.15))
        elif kind == "heading":
            y = w.para(block[1], x, y, width, c["heading"], int(c["heading"] * 1.25))
        elif kind == "line":
            y = w.para(block[1], x, y, width, c["body"], c["line"])
        elif kind == "lines":
            for s in block[1]:
                y = w.para(s, x, y, width, c["body"], c["line"])
        elif kind == "ings":
            y = compose(w, x + 30, y, width - 30, [("lines", [ingredient_text(i) for i in block[1]])])
        elif kind == "steps":
            num_w = w.font(c["body"]).getlength("00.  ")
            for n, s in enumerate(block[1], block[2]):
                w.text(f"{n}.", x, y, c["body"])
                y = w.para(s, x + num_w, y, width - num_w, c["body"], c["line"])
        else:
            raise ValueError(kind)
    return y


def recipe_blocks(key):
    r = RECIPES[key]
    return [
        ("title", r["name"]),
        ("gap", 8),
        ("heading", "Ingredients"),
        ("ings", r["ingredients"]),
        ("gap", 10),
        ("heading", "Method"),
        ("steps", r["steps"], 1),
    ]


def card_lemon(w):
    r = RECIPES["lemon"]
    crust = [i for i in r["ingredients"] if i["section"] == "Crust"]
    filling = [i for i in r["ingredients"] if i["section"] == "Filling"]
    y = compose(w, MARGIN, MARGIN, TEXT_W, [
        ("title", r["name"]),
        ("line", "Makes " + r["makes"]),
        ("gap", 12),
        ("heading", "Crust"),
        ("ings", crust),
        ("gap", 10),
        ("heading", "Filling"),
        ("ings", filling),
        ("gap", 10),
        ("heading", "Method"),
        ("steps", r["steps"], 1),
    ])
    assert y <= PAGE_H - MARGIN, y
    return []


def card_bean(w):
    r = RECIPES["bean"]
    y = compose(w, MARGIN, MARGIN, 580, [
        ("title", r["name"]),
        ("gap", 6),
        ("heading", "Ingredients"),
        ("ings", r["ingredients"]),
        ("gap", 8),
        ("heading", "Method"),
        ("steps", r["steps"], 1),
    ])
    assert y <= PAGE_H - MARGIN, y
    _, x, top, _ = next(a for a in w.anchors if a[0].startswith("Add the garlic"))
    w.draw.line((x + 592, top - 8, x + 592, top + 120), fill=BLUE_INK, width=3)
    for i, s in enumerate(BEAN_NOTE):
        w.text(s, x + 602, top - 14 + i * 62, 48, BLUE_INK)
    return []


def card_apple_front(w):
    r = RECIPES["apple"]
    y = compose(w, MARGIN, MARGIN, TEXT_W, [
        ("title", r["name"]),
        ("gap", 8),
        ("heading", "Ingredients"),
        ("ings", r["ingredients"]),
        ("gap", 10),
        ("heading", "Method"),
        ("steps", [r["split_front"]], 1),
    ])
    assert y <= PAGE_H - MARGIN, y
    return []


def card_apple_back(w):
    r = RECIPES["apple"]
    y = compose(w, MARGIN, MARGIN, TEXT_W, [
        ("line", r["split_back"]),
        ("steps", r["steps"][1:], 2),
    ])
    assert y <= PAGE_H - MARGIN, y
    return []


def card_corn(w):
    y = compose(w, MARGIN, MARGIN, TEXT_W, recipe_blocks("corn"))
    assert y <= PAGE_H - MARGIN, y
    return []


def card_salads(w):
    y = compose(w, MARGIN, MARGIN, TEXT_W, recipe_blocks("cucumber"))
    assert y < 680, y
    for x in range(MARGIN, PAGE_W - MARGIN, 24):
        w.draw.line((x, 700, x + 12, 700), fill=INK, width=2)
    y = compose(w, MARGIN, 730, TEXT_W, recipe_blocks("slaw"))
    assert y <= PAGE_H - MARGIN, y
    return []


def card_shopping(w):
    y = compose(w, MARGIN, MARGIN, TEXT_W, [
        ("title", "Shopping"),
        ("gap", 16),
        ("lines", SHOPPING_ITEMS),
    ])
    assert y <= PAGE_H - MARGIN, y
    return []


def card_oatmeal(w):
    r = RECIPES["oatmeal"]
    y = compose(w, MARGIN, MARGIN, TEXT_W, recipe_blocks("oatmeal"))
    assert y <= PAGE_H - MARGIN, y
    doubtful = next(i for i in r["ingredients"] if i.get("doubtful"))
    prefix = f"{doubtful['amount']} {doubtful['unit']}"
    _, x, top, size = next(a for a in w.anchors if a[0].startswith(prefix))
    bb = w.font(size).getbbox(doubtful["amount"])
    # Cover the left part of the digit. The right stroke stays visible.
    left = x + bb[0]
    return [(left - 10, top + bb[1] - 8, left + round(0.7 * (bb[2] - bb[0])), top + bb[3] + 8)]


def add_stains(page, boxes):
    overlay = Image.new("RGBA", page.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for box in boxes:
        draw.ellipse(box, fill=STAIN)
    overlay = overlay.filter(ImageFilter.GaussianBlur(2))
    return Image.alpha_composite(page.convert("RGBA"), overlay).convert("RGB")


def add_grain(img, rng):
    data = rng.randbytes(img.width * img.height * 3)
    grain = Image.frombytes("RGB", img.size, data).point(lambda v: v * 9 // 255)
    return ImageChops.add(img, grain, scale=1.0, offset=-4)


def render(path, style, tilt, sideways, draw_card, seed):
    page = Image.new("RGB", (PAGE_W, PAGE_H), BED)
    draw = ImageDraw.Draw(page)
    draw.rectangle((40, 40, PAGE_W - 41, PAGE_H - 41), fill=PAPER)
    writer = Writer(draw, style, seed)
    stains = draw_card(writer)
    if stains:
        page = add_stains(page, stains)
    if sideways:
        # Saved turned 90 degrees clockwise: the top of the card is on the right.
        page = page.rotate(-90, expand=True, fillcolor=BED)
    page = page.rotate(tilt, resample=Image.Resampling.BICUBIC, fillcolor=BED)
    page = add_grain(page, random.Random(seed))
    page.save(path, "JPEG", quality=80)


# (file, style, tilt in degrees, saved sideways, drawing function)
SCANS = [
    ("01 lemon squares.jpg", "typed", 0.6, False, card_lemon),
    ("02 bean soup.jpg", "hand", -0.9, False, card_bean),
    ("03 apple cake front.jpg", "hand", 0.5, False, card_apple_front),
    ("04 apple cake back.jpg", "hand", -0.7, False, card_apple_back),
    ("05 corn bread sideways.jpg", "typed", 0.6, True, card_corn),
    ("06 two salads.jpg", "typed", -0.4, False, card_salads),
    ("07 shopping list.jpg", "hand", 0.8, False, card_shopping),
    ("08 oatmeal cookies smudged.jpg", "hand", -0.6, False, card_oatmeal),
]


# ---------------------------------------------------------------- expected facts

def facts(key):
    r = RECIPES[key]
    keys = ("section", "amount", "unit", "food", "note")
    return {
        "name": r["name"],
        "makes": r.get("makes"),
        "ingredients": [
            {**{k: ing.get(k) for k in keys}, "doubtful": bool(ing.get("doubtful"))} for ing in r["ingredients"]
        ],
        "steps": len(r["steps"]),
    }


def expected_json():
    apple = RECIPES["apple"]
    oats = next(i for i in RECIPES["oatmeal"]["ingredients"] if i.get("doubtful"))
    files = {
        "01 lemon squares.jpg": {
            "page_type": "recipe", "turn_clockwise_to_upright": 0,
            "recipes": [facts("lemon")], "margin_notes": [],
        },
        "02 bean soup.jpg": {
            "page_type": "recipe", "turn_clockwise_to_upright": 0,
            "recipes": [facts("bean")], "margin_notes": [" ".join(BEAN_NOTE)],
        },
        "03 apple cake front.jpg": {
            "page_type": "recipe", "turn_clockwise_to_upright": 0,
            "recipes": [facts("apple")], "margin_notes": [],
            "ends_mid_sentence": True, "continues_on": "04 apple cake back.jpg",
        },
        "04 apple cake back.jpg": {
            "page_type": "continuation", "turn_clockwise_to_upright": 0,
            "recipes": [], "margin_notes": [],
            "starts_mid_sentence": True, "continues_from": "03 apple cake front.jpg",
            "numbered_steps": list(range(2, len(apple["steps"]) + 1)),
        },
        "05 corn bread sideways.jpg": {
            "page_type": "recipe", "turn_clockwise_to_upright": 270,
            "recipes": [facts("corn")], "margin_notes": [],
        },
        "06 two salads.jpg": {
            "page_type": "multi_recipe", "turn_clockwise_to_upright": 0,
            "recipes": [facts("cucumber"), facts("slaw")], "margin_notes": [],
        },
        "07 shopping list.jpg": {
            "page_type": "shopping_list", "turn_clockwise_to_upright": 0,
            "recipes": [], "margin_notes": [], "items": SHOPPING_ITEMS,
        },
        "08 oatmeal cookies smudged.jpg": {
            "page_type": "recipe", "turn_clockwise_to_upright": 0,
            "recipes": [facts("oatmeal")], "margin_notes": [],
        },
    }
    return {
        "about": "Facts for the made-up scans in samples/scans/. Written by make_samples.py; do not edit by hand.",
        "files": files,
        "groups": [["03 apple cake front.jpg", "04 apple cake back.jpg"]],
        "doubtful_amounts": [{
            "file": "08 oatmeal cookies smudged.jpg",
            "recipe": RECIPES["oatmeal"]["name"],
            "food": oats["food"],
            "unit": oats["unit"],
            "printed_amount": oats["amount"],
            "could_also_read_as": oats["could_read_as"],
        }],
    }


def main():
    SCAN_DIR.mkdir(exist_ok=True)
    for index, (name, style, tilt, sideways, draw_card) in enumerate(SCANS):
        render(SCAN_DIR / name, style, tilt, sideways, draw_card, SEED + index)
        print(f"wrote scans/{name}")
    text = json.dumps(expected_json(), indent=2, ensure_ascii=False) + "\n"
    (HERE / "expected.json").write_text(text, encoding="utf-8")
    print("wrote expected.json")


if __name__ == "__main__":
    main()
