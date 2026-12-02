from absolutly.config import Settings
from absolutly.models import PriceRange
from absolutly.pricing import compute_pricing, cost_from_range


def _s(**kw) -> Settings:
    base = dict(
        _env_file=None,
        usd_eur_rate=0.5,
        shipping_eur=4.0,
        margin_multiplier=2.0,
        fees_rate=0.0,
        vat_rate=0.25,
    )
    base.update(kw)
    return Settings(**base)


def test_cost_basis_defaults_to_smallest_tier_price():
    pr = PriceRange(min_usd=2.0, max_usd=4.0)
    assert cost_from_range(pr, "max") == 4.0
    assert cost_from_range(pr, "min") == 2.0
    assert cost_from_range(pr, "avg") == 3.0
    assert cost_from_range(PriceRange(min_usd=2.0), "max") == 2.0
    assert cost_from_range(PriceRange(), "max") is None


def test_pricing_formula():
    p = compute_pricing(PriceRange(min_usd=5.0, max_usd=10.0), _s())
    # custo = max = 10 USD -> 5 EUR; (5 + 4) * 2 = 18 -> *1.25 = 22.5 -> 22.99
    assert p.cost_usd == 10.0 and p.cost_eur == 5.0 and p.cost_basis == "max"
    assert p.sale_price_eur == 22.99


def test_pricing_fees_override_and_missing():
    assert compute_pricing(PriceRange(min_usd=10.0), _s(), override_eur=39.9).sale_price_eur == 39.9
    assert compute_pricing(PriceRange(), _s()).sale_price_eur is None
    assert compute_pricing(PriceRange(min_usd=10.0), _s(round_to_99=False)).sale_price_eur == 22.5
    # taxas de 10%: 18 * 1.1 = 19.8 -> *1.25 = 24.75 -> 24.99
    assert compute_pricing(PriceRange(min_usd=10.0), _s(fees_rate=0.10)).sale_price_eur == 24.99
