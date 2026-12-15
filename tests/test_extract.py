import base64
import io
import json
from types import SimpleNamespace

import anthropic
import httpx2 as httpx  # the HTTP library the anthropic package uses
import pytest
from conftest import make_recipe
from PIL import Image

from mealie_bulk_scan_importer import extract as ex
from mealie_bulk_scan_importer import store
from mealie_bulk_scan_importer.store import UserError

OPUS_COST = 0.042  # 3000 in, 1500 out at 4 and 20 dollars per million


# ---------------------------------------------------------------- fakes

class FakeClient:
    """Stands in for anthropic.Anthropic. `replies` is a list of replies or exceptions, used in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def reading_json(*recipes, rotations=(0,), page_type="recipe"):
    return json.dumps({"page_type": page_type, "page_note": "", "rotations": list(rotations),
                       "recipes": list(recipes)})


def reply(text=None, *, model="claude-opus-5-5", stop="end_turn", tokens=(3000, 1500)):
    text = text if text is not None else reading_json(make_recipe())
    return SimpleNamespace(model=model, stop_reason=stop, content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=tokens[0], output_tokens=tokens[1]))


def request():
    return httpx.Request("POST", "https://api.invalid/v1/messages")


def status_error(cls, status):
    return cls("nope", response=httpx.Response(status, request=request()), body=None)


def add_scan(run, name="a.jpg", size=(40, 20)):
    path = run.folder / name
    Image.new("RGB", size, "white").save(path)
    return path


def go(run, client, **kwargs):
    kwargs.setdefault("workers", 1)
    kwargs.setdefault("say", lambda *_: None)
    return ex.extract(run, client=client, **kwargs)


def incomplete(name, missing):
    return make_recipe(name=name, incomplete=True, incomplete_reason="cut off", missing_part=missing)


# ---------------------------------------------------------------- what is sent

def test_opus_request_has_fallback_and_the_agreed_shape(run):
    add_scan(run)
    client = FakeClient(reply())
    spent = go(run, client)
    sent = client.calls[0]
    assert sent["model"] == "claude-opus-5-5"
    assert sent["max_tokens"] == 16000
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"]["effort"] == "high"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert sent["fallbacks"] == "default"
    block = sent["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"
    assert spent == pytest.approx(OPUS_COST)
    saved = run.reading("a.jpg")
    assert saved["model"] == "claude-opus-5-5" and saved["cost"] == pytest.approx(OPUS_COST)
    assert saved["usage"] == {"input_tokens": 3000, "output_tokens": 1500}
    assert saved["files"] == ["a.jpg"]


def test_haiku_request_has_no_fallback(run):
    add_scan(run)
    client = FakeClient(reply(model="claude-haiku-5-5"))
    spent = go(run, client, model="claude-haiku-5-5")
    assert "betas" not in client.calls[0] and "fallbacks" not in client.calls[0]
    assert spent == pytest.approx(3000 * 0.10 / 1e6 + 1500 * 0.50 / 1e6)


def test_unknown_model_needs_prices(run):
    add_scan(run)
    client = FakeClient()
    with pytest.raises(UserError, match="cost limit"):
        go(run, client, model="some-new-model")
    assert client.calls == []


def test_unknown_model_with_prices_has_no_fallback(run):
    add_scan(run)
    client = FakeClient(reply(model="some-new-model"))
    spent = go(run, client, model="some-new-model", price_in=1.0, price_out=2.0)
    assert "betas" not in client.calls[0] and "fallbacks" not in client.calls[0]
    assert spent == pytest.approx(3000 / 1e6 + 1500 * 2 / 1e6)


def test_explicit_prices_win_over_the_table(run):
    add_scan(run)
    spent = go(run, FakeClient(reply()), price_in=1.0, price_out=1.0)
    assert spent == pytest.approx(4500 / 1e6)


def test_numbers_must_be_positive(run):
    for bad in ({"limit": 0}, {"workers": 0}, {"max_cost": 0}, {"max_cost": -1}):
        with pytest.raises(UserError):
            go(run, FakeClient(), **bad)


# ---------------------------------------------------------------- cost

def test_cost_sums_and_prices_a_fallback_model_by_its_own_rates(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    client = FakeClient(reply(), reply(model="claude-sonnet-5-5"))
    spent = go(run, client)
    sonnet = 3000 * 2 / 1e6 + 1500 * 10 / 1e6
    assert spent == pytest.approx(OPUS_COST + sonnet)
    assert run.reading("b.jpg")["model"] == "claude-sonnet-5-5"
    assert run.reading("b.jpg")["cost"] == pytest.approx(sonnet)


def test_unknown_serving_model_is_priced_at_the_highest_rate(run):
    add_scan(run)
    spent = go(run, FakeClient(reply(model="surprise-model")))
    assert spent == pytest.approx(3000 * 8 / 1e6 + 1500 * 40 / 1e6)


def test_cost_limit_stops_new_requests(run):
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        add_scan(run, name)
    client = FakeClient(reply(), reply(), reply())
    spent = go(run, client, max_cost=0.05)
    assert len(client.calls) == 2
    assert spent == pytest.approx(2 * OPUS_COST)
    assert run.reading("c.jpg") is None
    # the next run carries on with the one left
    go(run, FakeClient(reply()))
    assert run.reading("c.jpg") is not None


def test_failed_request_that_used_tokens_still_costs(run):
    add_scan(run)
    spent = go(run, FakeClient(reply(stop="refusal")))
    assert spent == pytest.approx(OPUS_COST)
    saved = run.reading("a.jpg")
    assert "declined" in saved["error"] and saved["cost"] == pytest.approx(OPUS_COST)


def test_max_tokens_has_a_readable_error(run):
    add_scan(run)
    go(run, FakeClient(reply(stop="max_tokens", text="{")))
    assert "max_tokens" in run.reading("a.jpg")["error"]


# ---------------------------------------------------------------- errors and retries

def test_other_errors_are_stored_and_retried_next_run(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    client = FakeClient(anthropic.APIConnectionError(request=request()), status_error(anthropic.RateLimitError, 429))
    go(run, client)
    assert "connection error" in run.reading("a.jpg")["error"]
    assert "rate limited" in run.reading("b.jpg")["error"]
    again = FakeClient(reply(), reply())
    go(run, again)
    assert len(again.calls) == 2
    assert "error" not in run.reading("a.jpg")
    # now both are read: nothing is sent
    nothing = FakeClient()
    go(run, nothing)
    assert nothing.calls == []


def test_api_status_error_is_stored(run):
    add_scan(run)
    go(run, FakeClient(status_error(anthropic.InternalServerError, 500)))
    assert run.reading("a.jpg")["error"].startswith("API error 500")


def test_bad_json_is_stored_as_an_error_and_still_costs(run):
    add_scan(run)
    spent = go(run, FakeClient(reply(text="not json")))
    assert "not valid JSON" in run.reading("a.jpg")["error"]
    assert spent == pytest.approx(OPUS_COST)


def test_rejected_key_stops_the_whole_run_with_one_error(run):
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        add_scan(run, name)
    client = FakeClient(status_error(anthropic.AuthenticationError, 401))
    with pytest.raises(UserError, match="rejected the API key"):
        go(run, client)
    assert len(client.calls) == 1
    assert run.reading("b.jpg") is None


@pytest.mark.parametrize(("error", "status", "message"), [
    (anthropic.PermissionDeniedError, 403, "refused access"),
    (anthropic.NotFoundError, 404, "could not find the model"),
])
def test_account_and_model_errors_stop_the_whole_run(run, error, status, message):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    client = FakeClient(status_error(error, status))
    with pytest.raises(UserError, match=message):
        go(run, client)
    assert len(client.calls) == 1 and run.reading("a.jpg") is None


def test_empty_credit_balance_stops_the_whole_run(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    client = FakeClient(anthropic.BadRequestError("Your credit balance is too low",
                                                  response=httpx.Response(400, request=request()), body=None))
    with pytest.raises(UserError, match="no credit left"):
        go(run, client)
    assert len(client.calls) == 1


def test_missing_key_stops_the_run(run):
    add_scan(run)
    client = FakeClient(TypeError('"Could not resolve authentication method. Expected api_key to be set"'))
    with pytest.raises(UserError, match="No Claude API key"):
        go(run, client)


# ---------------------------------------------------------------- page copies and rotation

def copy_size(run, name):
    with Image.open(run.page_path(name)) as picture:
        return picture.size


def sent_image_size(call, index=0):
    data = call["messages"][0]["content"][index]["source"]["data"]
    return Image.open(io.BytesIO(base64.b64decode(data))).size


def test_page_copy_is_turned_once_and_a_reread_sends_the_upright_copy(run):
    add_scan(run, "a.jpg", size=(40, 20))
    go(run, FakeClient(reply(reading_json(make_recipe(), rotations=[90]))))
    assert copy_size(run, "a.jpg") == (20, 40)
    assert run.reading("a.jpg")["rotations"] == [0]

    again = FakeClient(reply(reading_json(make_recipe(), rotations=[0])))
    go(run, again, redo=["a.jpg"])
    assert sent_image_size(again.calls[0]) == (20, 40)
    assert copy_size(run, "a.jpg") == (20, 40)


def test_a_wrong_number_of_rotations_is_ignored(run):
    add_scan(run, "a.jpg", size=(40, 20))
    go(run, FakeClient(reply(reading_json(make_recipe(), rotations=[90, 90]))))
    assert copy_size(run, "a.jpg") == (40, 20)
    assert run.reading("a.jpg")["rotations"] == [0]


def test_a_failed_read_leaves_no_unturned_copy_behind(run):
    add_scan(run, "a.jpg")
    go(run, FakeClient(anthropic.APIConnectionError(request=request())))
    assert not run.page_path("a.jpg").exists()


def test_pdf_is_sent_whole_and_a_page_copy_is_made(run):
    pdf = run.folder / "card.pdf"
    Image.new("RGB", (200, 100), "white").save(pdf)
    client = FakeClient(reply())
    go(run, client)
    block = client.calls[0]["messages"][0]["content"][0]
    assert block["type"] == "document" and block["source"]["media_type"] == "application/pdf"
    assert base64.b64decode(block["source"]["data"]) == pdf.read_bytes()
    assert run.page_path("card.pdf").exists()


def test_a_pdf_that_cannot_be_drawn_is_still_sent(run):
    (run.folder / "odd.pdf").write_bytes(b"%PDF-1.4 odd")
    client = FakeClient(reply())
    go(run, client)
    assert client.calls[0]["messages"][0]["content"][0]["type"] == "document"
    assert "error" not in run.reading("odd.pdf")


def test_a_corrupt_picture_is_an_error_reading(run):
    (run.folder / "bad.jpg").write_bytes(b"nope")
    client = FakeClient()
    go(run, client)
    assert client.calls == []
    assert "could not prepare" in run.reading("bad.jpg")["error"]


# ---------------------------------------------------------------- redo, together, protection

def read_one(run, name="a.jpg", recipe=None):
    add_scan(run, name)
    go(run, FakeClient(reply(reading_json(recipe or make_recipe()))))


def test_scans_already_read_are_skipped(run):
    read_one(run)
    client = FakeClient()
    go(run, client)
    assert client.calls == []


def test_redo_rereads_and_replaces(run):
    read_one(run)
    client = FakeClient(reply(reading_json(make_recipe(name="Better Name"))))
    go(run, client, redo=["a"])  # a stem is accepted
    assert run.reading("a.jpg")["recipes"][0]["name"] == "Better Name"


def test_redo_reads_only_the_named_scans(run):
    read_one(run)
    add_scan(run, "unread.jpg")
    client = FakeClient(reply())
    go(run, client, redo=["a.jpg"])
    assert len(client.calls) == 1 and run.reading("unread.jpg") is None


def test_redo_with_a_review_is_refused_without_force(run):
    read_one(run)
    run.save_review("a.jpg", 0, status=store.APPROVED)
    client = FakeClient(reply())
    with pytest.raises(UserError, match="a.jpg.*review"):
        go(run, client, redo=["a.jpg"])
    assert client.calls == [] and run.has_review("a.jpg")


def test_force_drops_the_review_only_after_the_new_reading_worked(run):
    read_one(run)
    run.save_review("a.jpg", 0, status=store.APPROVED)
    go(run, FakeClient(anthropic.APIConnectionError(request=request())), redo=["a.jpg"], force=True)
    assert run.has_review("a.jpg")
    assert run.reading("a.jpg")["recipes"][0]["name"] == "Lemon Squares"
    go(run, FakeClient(reply(reading_json(make_recipe(name="New")))), redo=["a.jpg"], force=True)
    assert not run.has_review("a.jpg")
    assert run.reading("a.jpg")["recipes"][0]["name"] == "New"


def test_uploaded_scans_are_refused_even_with_force(run):
    read_one(run)
    store.UploadRecord(run, "http://mealie.invalid").put("a.jpg", 0, id="x1", slug="s", name="n", status="done")
    client = FakeClient(reply())
    for force in (False, True):
        with pytest.raises(UserError, match="Mealie"):
            go(run, client, redo=["a.jpg"], force=force)
    assert client.calls == []


def test_failed_redo_keeps_the_earlier_good_reading(run):
    read_one(run)
    go(run, FakeClient(status_error(anthropic.InternalServerError, 500)), redo=["a.jpg"])
    kept = run.reading("a.jpg")
    assert "error" not in kept and kept["recipes"][0]["name"] == "Lemon Squares"
    assert run.page_path("a.jpg").exists()


def test_together_reads_two_scans_as_one_page_in_the_given_order(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg", size=(30, 30))
    client = FakeClient(reply(reading_json(make_recipe(), rotations=[0, 0])))
    go(run, client, together=["b.jpg", "a.jpg"])
    content = client.calls[0]["messages"][0]["content"]
    assert [c["type"] for c in content] == ["image", "image", "text"]
    assert sent_image_size(client.calls[0], 0) == (30, 30)
    assert run.reading("b.jpg")["files"] == ["b.jpg", "a.jpg"]
    assert run.reading("a.jpg") == {"page_type": "merged", "merged_into": "b.jpg", "recipes": [],
                                    "files": ["a.jpg"]}


def test_together_needs_two_scans(run):
    add_scan(run)
    with pytest.raises(UserError, match="at least two"):
        go(run, FakeClient(), together=["a.jpg"])


def test_together_with_a_review_is_refused_without_force(run):
    read_one(run, "a.jpg")
    add_scan(run, "b.jpg")
    go(run, FakeClient(reply()))
    run.save_review("a.jpg", 0, status=store.SKIPPED)
    with pytest.raises(UserError, match="a.jpg"):
        go(run, FakeClient(reply()), together=["a.jpg", "b.jpg"])


def test_redoing_a_merged_scan_sends_the_others_back_to_unread_and_reads_them_again(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    go(run, FakeClient(reply(reading_json(make_recipe(), rotations=[0, 0]))), together=["a.jpg", "b.jpg"])
    assert run.reading("b.jpg")["page_type"] == "merged"

    client = FakeClient(reply(reading_json(make_recipe(name="B alone"))),
                        reply(reading_json(make_recipe(name="A alone"))))
    go(run, client, redo=["b.jpg"])
    assert len(client.calls) == 2  # b is redone, then a is read again because its joined reading is gone
    assert run.reading("b.jpg")["recipes"][0]["name"] == "B alone"
    assert run.reading("a.jpg")["recipes"][0]["name"] == "A alone"
    assert run.reading("a.jpg")["files"] == ["a.jpg"]


def test_redoing_the_first_of_a_group_frees_the_merged_scan(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    go(run, FakeClient(reply(reading_json(make_recipe(), rotations=[0, 0]))), together=["a.jpg", "b.jpg"])
    client = FakeClient(reply(reading_json(make_recipe(name="A alone"))),
                        reply(reading_json(make_recipe(name="B alone"))))
    go(run, client, redo=["a.jpg"])
    assert run.reading("b.jpg")["recipes"][0]["name"] == "B alone"


def test_a_review_on_a_merged_group_protects_the_scans_in_it(run):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    go(run, FakeClient(reply(reading_json(make_recipe(), rotations=[0, 0]))), together=["a.jpg", "b.jpg"])
    run.save_review("a.jpg", 0, status=store.APPROVED)
    with pytest.raises(UserError, match="a.jpg"):
        go(run, FakeClient(), redo=["b.jpg"])


# ---------------------------------------------------------------- joining split recipes

def read_split_pair(run, first="end", second="beginning"):
    add_scan(run, "a.jpg")
    add_scan(run, "b.jpg")
    client = FakeClient(reply(reading_json(incomplete("Pie", first))),
                        reply(reading_json(incomplete("Pie", second))))
    go(run, client, join=False)


def test_split_recipe_is_joined(run):
    read_split_pair(run)
    client = FakeClient(reply(reading_json(make_recipe(name="Pie"), rotations=[0, 0])))
    spent = go(run, client)
    assert len(client.calls) == 1
    assert len(client.calls[0]["messages"][0]["content"]) == 3  # two images and the text
    joined = run.reading("a.jpg")
    assert joined["files"] == ["a.jpg", "b.jpg"] and not joined["recipes"][0]["incomplete"]
    assert run.reading("b.jpg")["merged_into"] == "a.jpg"
    assert spent == pytest.approx(OPUS_COST)


def test_back_scanned_first_is_joined_in_reading_order(run):
    read_split_pair(run, first="beginning", second="end")
    client = FakeClient(reply(reading_json(make_recipe(name="Pie"), rotations=[0, 0])))
    go(run, client)
    assert run.reading("b.jpg")["files"] == ["b.jpg", "a.jpg"]


def test_failed_join_keeps_the_singles_and_is_tried_again_next_time(run):
    read_split_pair(run)
    go(run, FakeClient(status_error(anthropic.InternalServerError, 500)))
    assert run.reading("a.jpg")["files"] == ["a.jpg"] and "join_tried" not in run.reading("a.jpg")
    retry = FakeClient(reply(reading_json(make_recipe(name="Pie"), rotations=[0, 0])))
    go(run, retry)
    assert len(retry.calls) == 1


def test_join_that_changes_nothing_is_not_repeated(run):
    read_split_pair(run)
    still = reading_json(incomplete("Pie", "end"), incomplete("Pie", "beginning"), rotations=[0, 0])
    spent = go(run, FakeClient(reply(still)))
    assert spent == pytest.approx(OPUS_COST)
    for name in ("a.jpg", "b.jpg"):
        saved = run.reading(name)
        assert saved["join_tried"] is True and saved["files"] == [name] and len(saved["recipes"]) == 1
    quiet = FakeClient()
    go(run, quiet)
    assert quiet.calls == []


def test_join_is_skipped_for_a_reviewed_scan(run):
    read_split_pair(run)
    run.save_review("a.jpg", 0, status=store.APPROVED)
    client = FakeClient()
    go(run, client)
    assert client.calls == [] and run.has_review("a.jpg")


def test_join_is_skipped_for_an_uploaded_scan(run):
    read_split_pair(run)
    store.UploadRecord(run, "http://mealie.invalid").put("b.jpg", 0, id="x1", slug="s", name="n", status="done")
    client = FakeClient()
    go(run, client)
    assert client.calls == []


def test_join_can_be_turned_off(run):
    read_split_pair(run)
    client = FakeClient()
    go(run, client, join=False)
    assert client.calls == []


def test_progress_lines_show_the_running_cost_and_the_next_step(run):
    add_scan(run)
    lines = []
    ex.extract(run, client=FakeClient(reply()), workers=1, say=lines.append)
    assert any("a.jpg" in line and "$0.04 so far" in line for line in lines)
    assert "Next:" in lines[-1] and "review" in lines[-1]
