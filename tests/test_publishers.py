import json

import httpx

from absolutly.http import request_with_retry
from absolutly.models import PublishStatus
from absolutly.publishers import OLXClient, OLXPublisher, VSNPublisher


def _olx_transport(calls: list, required_attrs=()):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers, request.content))
        path = request.url.path
        if path.endswith("/open/oauth/token"):
            return httpx.Response(200, json={"access_token": "AT", "expires_in": 3600, "refresh_token": "RT"})
        if path.endswith("/partner/categories/99/attributes"):
            attrs = [{"code": "state", "validation": {"required": True}}]
            attrs += [{"code": c, "validation": {"required": True}} for c in required_attrs]
            return httpx.Response(200, json={"data": attrs})
        if path.endswith("/partner/adverts") and request.method == "POST":
            return httpx.Response(
                200, json={"data": {"id": 555, "status": "new", "url": "https://www.olx.pt/d/anuncio/555"}}
            )
        if path.endswith("/partner/adverts/555/commands"):
            return httpx.Response(204)
        return httpx.Response(404, json={"error": "nope"})

    return httpx.MockTransport(handler)


def _ready(product):
    product.landing_url = "https://example.test/site/x/"
    product.public_image_urls = ["https://example.test/site/x/img/01.jpg"]
    return product


def test_olx_publish_creates_and_activates(product, settings):
    _ready(product)
    calls: list = []
    client = OLXClient(settings.olx, transport=_olx_transport(calls))
    pub = OLXPublisher(settings.olx, client=client, contact_name="Loja Teste", contact_phone="+351910000000")

    result = pub.publish(product)

    assert result.status == PublishStatus.published, result.message
    assert result.external_id == "555" and result.url.endswith("/555")
    methods = [(m, p) for m, p, _, _ in calls]
    assert ("POST", "/api/open/oauth/token") in methods
    assert ("GET", "/api/partner/categories/99/attributes") in methods
    assert ("POST", "/api/partner/adverts") in methods
    assert ("POST", "/api/partner/adverts/555/commands") in methods
    create = next(c for c in calls if c[1] == "/api/partner/adverts")
    assert create[2]["Version"] == "2.0" and create[2]["Authorization"] == "Bearer AT"
    body = json.loads(create[3])
    assert body["category_id"] == 99 and body["location"] == {"city_id": 1234}
    assert body["price"]["currency"] == "EUR" and body["images"] == [
        {"url": "https://example.test/site/x/img/01.jpg"}
    ]
    assert body["contact"] == {"name": "Loja Teste", "phone": "+351910000000"}
    assert len(body["title"]) <= 70 and "<" not in body["description"]
    assert "Mais fotos e detalhes" in body["description"]


def test_olx_reports_missing_required_category_attributes(product, settings):
    _ready(product)
    pub = OLXPublisher(
        settings.olx,
        client=OLXClient(settings.olx, transport=_olx_transport([], ("brand",))),
        contact_name="Loja Teste",
    )
    result = pub.publish(product)
    assert result.status == PublishStatus.failed
    assert "brand" in result.message and "olx_attributes" in result.message

    product.overrides["olx_attributes"] = {"brand": "Generic"}
    result = pub.publish(product)
    assert result.status == PublishStatus.published
    assert {"code": "brand", "value": "Generic"} in result.payload["attributes"]


def test_olx_requires_public_images(product, settings):
    pub = OLXPublisher(
        settings.olx, client=OLXClient(settings.olx, transport=_olx_transport([])), contact_name="x"
    )
    result = pub.publish(product)
    assert result.status == PublishStatus.failed
    assert "imagens" in result.message


def test_olx_dry_run_saves_payload(product, settings):
    pub = OLXPublisher(settings.olx, client=OLXClient(settings.olx, transport=_olx_transport([])))
    result = pub.publish(product, dry_run=True)
    assert result.status == PublishStatus.dry_run
    assert result.payload["title"]


def test_vsn_publish_retries_on_503(product, settings, monkeypatch):
    monkeypatch.setattr("absolutly.http.time.sleep", lambda s: None)
    seen = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["n"] += 1
        if seen["n"] == 1:
            return httpx.Response(503, text="busy")
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"id": 42, "url": "https://vsn.example.test/p/42"})

    pub = VSNPublisher(settings.vsn, transport=httpx.MockTransport(handler))
    result = pub.publish(product)
    assert result.status == PublishStatus.published and result.external_id == "42"
    assert seen["n"] == 2 and seen["auth"] == "Bearer t0k"
    assert seen["body"]["sku"] == product.slug and seen["body"]["price"]["currency"] == "EUR"


def test_vsn_unconfigured_is_dry_run(product, settings):
    settings.vsn.api_url = ""
    result = VSNPublisher(settings.vsn).publish(product)
    assert result.status == PublishStatus.dry_run


def test_request_with_retry_gives_up_after_retries(monkeypatch):
    monkeypatch.setattr("absolutly.http.time.sleep", lambda s: None)
    n = {"c": 0}

    def handler(request):
        n["c"] += 1
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        r = request_with_retry(c, "GET", "https://x.test/", retries=2)
    assert r.status_code == 500 and n["c"] == 3
