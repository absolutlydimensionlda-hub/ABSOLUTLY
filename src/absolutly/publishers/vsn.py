"""Publicador para o site de venda VSN.

Não existe uma API pública documentada para a VSN, por isso este publicador é genérico:
envia um JSON normalizado (título, descrição, preço, imagens, specs, URL da landing page)
por POST para `VSN_API_URL`, autenticado por header, com retries em 429/5xx. Para adaptar
a outro formato (WooCommerce, Shopify, formulário próprio…) basta sobrepor `build_payload`/`_send`.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..config import VSNSettings
from ..http import request_with_retry
from ..models import Product, PublishResult, PublishStatus
from .base import BasePublisher, PublishError


class VSNPublisher(BasePublisher):
    channel = "vsn"

    def __init__(self, settings: VSNSettings, transport: httpx.BaseTransport | None = None):
        self.s = settings
        self._transport = transport

    @property
    def configured(self) -> bool:
        return self.s.configured

    def build_payload(self, product: Product) -> dict[str, Any]:
        listing = product.listing
        return {
            "sku": product.slug,
            "title": listing.title if listing else product.source.title,
            "subtitle": listing.subtitle if listing else "",
            "short_description": listing.short_description if listing else product.source.description[:160],
            "description_html": listing.description_html if listing else "",
            "bullets": listing.bullets if listing else [],
            "specs": listing.specs if listing else product.source.attributes,
            "keywords": listing.seo_keywords if listing else [],
            "condition": listing.condition if listing else "new",
            "price": {"amount": product.pricing.sale_price_eur, "currency": "EUR", "vat_included": True},
            "images": product.public_image_urls,
            "landing_url": product.landing_url,
            "tags": product.tags,
            "source": {
                "marketplace": "alibaba",
                "url": product.source.url,
                "product_id": product.source.product_id,
            },
        }

    def _send(self, product: Product, payload: dict[str, Any]) -> PublishResult:
        headers = {"Accept": "application/json"}
        if self.s.api_token:
            headers[self.s.auth_header] = f"{self.s.auth_scheme} {self.s.api_token}".strip()
        try:
            with httpx.Client(timeout=self.s.timeout, transport=self._transport) as client:
                r = request_with_retry(client, "POST", self.s.api_url, json=payload, headers=headers)
        except httpx.HTTPError as e:
            raise PublishError(f"VSN: erro de rede: {e}") from e
        if r.status_code >= 400:
            raise PublishError(f"VSN: {r.status_code}: {r.text[:500]}")
        try:
            body = r.json() if r.content else {}
        except ValueError:
            body = {}
        ext = body.get("id") or body.get("product_id") or body.get("sku")
        url = body.get("url") or body.get("permalink")
        return PublishResult(
            channel=self.channel,
            status=PublishStatus.published,
            external_id=str(ext) if ext else None,
            url=url,
            message="Produto enviado para a VSN.",
            payload=payload,
        )
