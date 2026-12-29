"""Reading a large JSON array one item at a time, whatever the chunk boundaries."""

import io
import json

import pytest

from dispatcharr_reliability.jsonstream import json_items

ITEMS = [
    {"id": 1, "title": 'Brackets ] [ } { and "quotes"', "tags": [1, [2, {"x": None}]]},
    {"id": "dummy-standard-2", "title": "Café ✓", "n": -1.5e3, "ok": True},
    {"id": 3, "title": "", "nested": {"a": {"b": []}}},
]


@pytest.mark.parametrize("chunk", [1, 2, 7, 64, 65536])
def test_yields_each_item_of_an_array_under_a_key_across_any_chunk_size(chunk):
    body = json.dumps({"data": ITEMS}, ensure_ascii=False).encode()
    assert list(json_items(io.BytesIO(body), "data", chunk=chunk)) == ITEMS


@pytest.mark.parametrize("chunk", [1, 5, 65536])
def test_yields_each_item_of_a_top_level_array_with_whitespace(chunk):
    body = json.dumps(ITEMS, indent=2).encode()
    assert list(json_items(io.BytesIO(body), chunk=chunk)) == ITEMS


def test_skips_other_keys_before_the_one_asked_for():
    body = json.dumps({"count": 2, "meta": {"data": ["not this"]}, "data": [1, 2], "after": [3]}).encode()
    assert list(json_items(io.BytesIO(body), "data", chunk=3)) == [1, 2]


def test_an_empty_or_missing_array_yields_nothing():
    assert list(json_items(io.BytesIO(b'{"data":[]}'), "data")) == []
    assert list(json_items(io.BytesIO(b"[ ]"))) == []
    assert list(json_items(io.BytesIO(b'{"other":[1]}'), "data")) == []


def test_a_truncated_body_raises():
    with pytest.raises(ValueError):
        list(json_items(io.BytesIO(b'{"data":[{"id":1},{"id":'), "data", chunk=4))
