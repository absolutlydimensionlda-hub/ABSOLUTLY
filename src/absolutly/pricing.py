"""Cálculo do preço de venda em EUR a partir do custo Alibaba (USD).

Nota: no Alibaba o preço mais baixo do intervalo só se aplica a grandes quantidades.
Quem compra poucas unidades paga o preço do escalão mais pequeno (o valor mais alto),
por isso o custo base por omissão é `max` (configurável: ABSOLUTLY_COST_BASIS).
"""

from __future__ import annotations

import math

from .config import Settings
from .models import PriceRange, Pricing


def cost_from_range(price: PriceRange, basis: str) -> float | None:
    lo, hi = price.min_usd, price.max_usd
    if lo is None and hi is None:
        return None
    lo = lo if lo is not None else hi
    hi = hi if hi is not None else lo
    if basis == "min":
        return lo
    if basis == "avg":
        return round((lo + hi) / 2, 4)
    return hi


def compute_pricing(price: PriceRange, settings: Settings, override_eur: float | None = None) -> Pricing:
    """custo USD -> EUR -> + envio -> x margem -> + taxas -> + IVA -> arredondar a ,99.

    Se `override_eur` for dado, é usado diretamente como preço de venda.
    """
    cost_usd = cost_from_range(price, settings.cost_basis)
    cost_eur = round(cost_usd * settings.usd_eur_rate, 2) if cost_usd is not None else None

    if override_eur is not None:
        sale: float | None = float(override_eur)
    elif cost_eur is None:
        sale = None
    else:
        base = (cost_eur + settings.shipping_eur) * settings.margin_multiplier
        base = base * (1 + settings.fees_rate)
        sale = base * (1 + settings.vat_rate)
        if settings.round_to_99:
            sale = math.floor(sale) + 0.99 if sale >= 1 else round(sale, 2)
        sale = round(sale, 2)

    return Pricing(
        cost_usd=cost_usd,
        cost_basis=settings.cost_basis,
        cost_eur=cost_eur,
        shipping_eur=settings.shipping_eur,
        sale_price_eur=sale,
    )
