"""Cliente e publicador para a OLX Portugal (Partner API v2).

Referência: https://developer.olx.pt  (base https://www.olx.pt/api/, header `Version: 2.0`)
  - OAuth2:  POST open/oauth/token
             grant_type=client_credentials | authorization_code | refresh_token, scope "v2 read write"
  - Anúncios: POST partner/adverts, PUT partner/adverts/{id},
              POST partner/adverts/{id}/commands {"command": "activate"}
  - Apoio:    GET partner/categories, partner/categories/{id}/attributes, partner/categories/suggestion?q=,
              partner/cities?..., partner/cities/{id}/districts
Para publicar anúncios em nome de uma conta OLX é necessário um token de utilizador
(authorization_code -> refresh_token). Com client_credentials só é possível consultar dados públicos.

Antes de criar o anúncio, o publicador valida os atributos obrigatórios da categoria e o
tamanho de título/descrição, para falhar cedo com uma mensagem clara em vez de um 400 opaco.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import OLXSettings
from ..http import request_with_retry
from ..models import Product, PublishResult, PublishStatus
from .base import BasePublisher, PublishError

TITLE_MAX = 70
DESCRIPTION_MIN = 80
DESCRIPTION_MAX = 9000


class OLXClient:
    def __init__(self, settings: OLXSettings, transport: httpx.BaseTransport | None = None):
        self.s = settings
        self.base = settings.base_url.rstrip("/") + "/"
        self._http = httpx.Client(
            base_url=self.base,
            timeout=40,
            transport=transport,
            headers={"Accept": "application/json", "Version": "2.0"},
        )
        self._token: str | None = None
        self._expires_at: float = 0
        self._attr_cache: dict[int, list[dict]] = {}

    # --- OAuth -----------------------------------------------------------
    def _load_cached_token(self) -> None:
        p = Path(self.s.token_cache)
        if p.exists():
            try:
                data = json.loads(p.read_text())
                if data.get("expires_at", 0) > time.time() + 60:
                    self._token, self._expires_at = data["access_token"], data["expires_at"]
                if data.get("refresh_token") and not self.s.refresh_token:
                    self.s.refresh_token = data["refresh_token"]
            except (json.JSONDecodeError, KeyError):
                pass

    def _save_token(self, data: dict) -> None:
        payload = {
            "access_token": data["access_token"],
            "expires_at": time.time() + int(data.get("expires_in", 3600)),
            "refresh_token": data.get("refresh_token") or self.s.refresh_token,
        }
        try:
            Path(self.s.token_cache).write_text(json.dumps(payload))
        except OSError:
            pass

    def authorize_url(self, redirect_uri: str, state: str = "absolutly") -> str:
        host = self.base.split("/api/")[0]
        return (
            f"{host}/oauth/authorize/?client_id={self.s.client_id}&response_type=code&state={state}"
            f"&scope=read+write+v2&redirect_uri={redirect_uri}"
        )

    def exchange_code(self, code: str, redirect_uri: str) -> dict:
        return self._token_request(
            {
                "grant_type": "authorization_code",
                "client_id": self.s.client_id,
                "client_secret": self.s.client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "scope": "v2 read write",
            }
        )

    def _token_request(self, data: dict) -> dict:
        r = request_with_retry(self._http, "POST", "open/oauth/token", json=data)
        if r.status_code >= 400:
            raise PublishError(f"OLX OAuth falhou ({r.status_code}): {r.text[:300]}")
        tok = r.json()
        self._token, self._expires_at = tok["access_token"], time.time() + int(tok.get("expires_in", 3600))
        self._save_token(tok)
        return tok

    def token(self) -> str:
        if self._token and time.time() < self._expires_at - 60:
            return self._token
        self._load_cached_token()
        if self._token and time.time() < self._expires_at - 60:
            return self._token
        base = {"client_id": self.s.client_id, "client_secret": self.s.client_secret}
        if self.s.refresh_token:
            self._token_request(
                {**base, "grant_type": "refresh_token", "refresh_token": self.s.refresh_token}
            )
        else:
            self._token_request({**base, "grant_type": "client_credentials", "scope": "v2 read write"})
        return self._token  # type: ignore[return-value]

    # --- pedidos genéricos ----------------------------------------------
    def request(self, method: str, path: str, **kw) -> Any:
        headers = {"Authorization": f"Bearer {self.token()}"}
        r = request_with_retry(self._http, method, path, headers=headers, **kw)
        if r.status_code == 401:  # token expirado -> renova uma vez
            self._token = None
            headers["Authorization"] = f"Bearer {self.token()}"
            r = request_with_retry(self._http, method, path, headers=headers, **kw)
        if r.status_code >= 400:
            raise PublishError(f"OLX {method} {path} -> {r.status_code}: {r.text[:500]}")
        if r.status_code == 204 or not r.content:
            return None
        body = r.json()
        return body.get("data", body) if isinstance(body, dict) else body

    # --- recursos ----------------------------------------------------------
    def me(self) -> dict:
        return self.request("GET", "partner/users/me")

    def categories(self) -> list[dict]:
        return self.request("GET", "partner/categories")

    def category_attributes(self, category_id: int) -> list[dict]:
        if category_id not in self._attr_cache:
            self._attr_cache[category_id] = (
                self.request("GET", f"partner/categories/{category_id}/attributes") or []
            )
        return self._attr_cache[category_id]

    def suggest_category(self, query: str) -> list[dict]:
        return self.request("GET", "partner/categories/suggestion", params={"q": query}) or []

    def cities(self, **params) -> list[dict]:
        return self.request("GET", "partner/cities", params=params)

    def districts(self, city_id: int) -> list[dict]:
        return self.request("GET", f"partner/cities/{city_id}/districts")

    def create_advert(self, payload: dict) -> dict:
        return self.request("POST", "partner/adverts", json=payload)

    def update_advert(self, advert_id: int, payload: dict) -> dict:
        return self.request("PUT", f"partner/adverts/{advert_id}", json=payload)

    def get_advert(self, advert_id: int) -> dict:
        return self.request("GET", f"partner/adverts/{advert_id}")

    def activate(self, advert_id: int) -> None:
        self.request("POST", f"partner/adverts/{advert_id}/commands", json={"command": "activate"})

    def deactivate(self, advert_id: int, is_success: bool = True) -> None:
        self.request(
            "POST",
            f"partner/adverts/{advert_id}/commands",
            json={"command": "deactivate", "is_success": is_success},
        )


class OLXPublisher(BasePublisher):
    channel = "olx"

    def __init__(
        self,
        settings: OLXSettings,
        client: OLXClient | None = None,
        contact_name: str = "",
        contact_phone: str = "",
    ):
        self.s = settings
        self.client = client or OLXClient(settings)
        self.contact_name = contact_name
        self.contact_phone = contact_phone

    @property
    def configured(self) -> bool:
        return self.s.configured

    @staticmethod
    def _plain(text: str) -> str:
        text = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"[ \t]+", " ", text).strip()

    def resolve_category(self, product: Product) -> int | None:
        if product.overrides.get("olx_category_id"):
            return int(product.overrides["olx_category_id"])
        if self.s.default_category_id:
            return self.s.default_category_id
        if not self.configured:
            return None
        hint = (product.listing.category_hint if product.listing else "") or product.display_title
        try:
            for q in (hint.split(">")[-1].strip(), product.display_title):
                sugg = self.client.suggest_category(q)
                if sugg:
                    return int(sugg[0]["id"])
        except PublishError:
            pass
        return None

    def build_payload(self, product: Product) -> dict[str, Any]:
        listing = product.listing
        title = (listing.olx_title if listing else product.source.title)[:TITLE_MAX]
        description = self._plain(listing.olx_description if listing else product.source.description)
        if product.landing_url:
            description = f"{description}\n\nMais fotos e detalhes: {product.landing_url}"
        description = description[:DESCRIPTION_MAX]
        location: dict[str, Any] = {"city_id": self.s.city_id}
        if self.s.district_id:
            location["district_id"] = self.s.district_id
        attributes = [
            {"code": "state", "value": "new" if (listing is None or listing.condition == "new") else "used"}
        ]
        for code, value in (product.overrides.get("olx_attributes") or {}).items():
            attributes.append({"code": str(code), "value": str(value)})
        payload: dict[str, Any] = {
            "title": title,
            "description": description,
            "category_id": product.overrides.get("olx_category_id") or self.s.default_category_id,
            "advertiser_type": self.s.advertiser_type,
            "external_id": product.slug,
            "external_url": product.landing_url,
            "contact": {
                "name": product.overrides.get("contact_name") or self.contact_name,
                "phone": product.overrides.get("contact_phone") or self.contact_phone,
            },
            "location": location,
            "images": [{"url": u} for u in product.public_image_urls[:8]],
            "attributes": attributes,
        }
        if product.pricing.sale_price_eur:
            payload["price"] = {
                "value": round(product.pricing.sale_price_eur, 2),
                "currency": "EUR",
                "negotiable": product.pricing.negotiable,
                "trade": False,
                "budget": False,
            }
        return payload

    def validate(self, payload: dict[str, Any]) -> list[str]:
        """Verificações locais + atributos obrigatórios da categoria (via API). Devolve os problemas."""
        problems: list[str] = []
        if not payload.get("images"):
            problems.append(
                "sem imagens: a OLX exige imagens por URL público (publica a landing page primeiro)"
            )
        if not payload.get("category_id"):
            problems.append("sem categoria: define OLX_DEFAULT_CATEGORY_ID ou 'olx_category_id' no produto")
        if len(payload.get("description", "")) < DESCRIPTION_MIN:
            problems.append(f"descrição demasiado curta (< {DESCRIPTION_MIN} caracteres)")
        if not payload.get("contact", {}).get("name"):
            problems.append("contacto sem nome (ABSOLUTLY_CONTACT_NAME)")
        if payload.get("category_id") and self.configured:
            try:
                attrs = self.client.category_attributes(int(payload["category_id"]))
            except PublishError as e:
                attrs = []
                problems.append(f"não foi possível ler os atributos da categoria: {e}")
            present = {a["code"] for a in payload.get("attributes", [])}
            missing = [
                a.get("code")
                for a in attrs
                if a.get("code") and (a.get("validation") or {}).get("required") and a["code"] not in present
            ]
            if missing:
                problems.append(
                    "atributos obrigatórios da categoria em falta: "
                    + ", ".join(missing)
                    + " (define 'olx_attributes' no produto)"
                )
        return problems

    def _send(self, product: Product, payload: dict[str, Any]) -> PublishResult:
        if not payload.get("category_id"):
            payload["category_id"] = self.resolve_category(product)
        problems = self.validate(payload)
        if problems:
            raise PublishError("Anúncio OLX inválido: " + "; ".join(problems))
        existing = product.publications.get(self.channel)
        if existing and existing.external_id and existing.status == PublishStatus.published:
            advert = self.client.update_advert(int(existing.external_id), payload)
        else:
            advert = self.client.create_advert(payload)
        advert_id = advert.get("id")
        if (
            advert_id
            and self.s.auto_activate
            and advert.get("status") in (None, "new", "unconfirmed", "disabled")
        ):
            try:
                self.client.activate(int(advert_id))
            except PublishError as e:
                return PublishResult(
                    channel=self.channel,
                    status=PublishStatus.published,
                    external_id=str(advert_id),
                    url=advert.get("url"),
                    message=f"Criado mas não ativado: {e}",
                    payload=payload,
                )
        return PublishResult(
            channel=self.channel,
            status=PublishStatus.published,
            external_id=str(advert_id),
            url=advert.get("url"),
            message="Anúncio criado na OLX.",
            payload=payload,
        )
