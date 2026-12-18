from decimal import Decimal

import pytest

from app.billing import Rates, ceiling, price, usage


def test_tiered_billing():
    r = Rates(input=2, output=8, cached=Decimal(".125"), reasoning=9).scaled()
    m = {
        "ip": 2000,
        "op": 8000,
        "rates": r,
        "long_after": 100,
        "long": {k: 2 * v for k, v in r.items()},
    }
    counts = usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 40,
            "prompt_tokens_details": {"cached_tokens": 20},
            "completion_tokens_details": {"reasoning_tokens": 30},
        }
    )
    assert price(m, counts) == 80 * 2000 + 20 * 125 + 10 * 8000 + 30 * 9000
    assert price(m, (101, 40, 20, 30)) == 2 * (price(m, counts) + 2000)
    assert ceiling(m, 101, 40) == (2 * (101 * 2000 + 40 * 9000), 141)


@pytest.mark.parametrize(
    "bad",
    [
        {"prompt_tokens": 0},
        {"completion_tokens": -1},
        {"completion_tokens": True},
        {"total_tokens": 1},
        {"prompt_tokens_details": {"cached_tokens": 99}},
        {"completion_tokens_details": {"reasoning_tokens": 99}},
    ],
)
def test_invalid_usage_never_refunds(bad):
    assert usage(dict({"prompt_tokens": 10, "completion_tokens": 10}, **bad)) is None


def test_omitted_premium_breakdown():
    m = {"rates": dict(input=1000, cached=500, output=2000, reasoning=3000)}
    u = {"prompt_tokens": 10, "completion_tokens": 5}
    assert usage(u, m) is None
    u["completion_tokens_details"] = {"reasoning_tokens": 3}
    assert price(m, usage(u, m)) == 23000


def test_reviewed_catalog(monkeypatch, tmp_path):
    import json

    from app.billing import live_profiles

    path = tmp_path / "test.json"
    monkeypatch.setenv("PRICING_FILE", str(path))
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    entry = dict(
        provider="openai",
        version="EXAMPLE",
        valid_until="2099-01-01T00:00:00Z",
        max_input=1000,
        max_output=500,
        standard=dict(input=1, output=2, cached=0.5, reasoning=2),
    )

    def load():
        path.write_text(json.dumps({"chat": entry}))
        return live_profiles()

    with pytest.raises(ValueError):
        load()
    entry["version"] = "manual-review-1"
    assert load()["chat"]["rates"]["cached"] == 500
    entry["valid_until"] = "2000-01-01T00:00:00Z"
    with pytest.raises(ValueError):
        load()
