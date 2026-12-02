"""Captação de produtos em páginas de detalhe do Alibaba.com.

Estratégia: carregar a página com Playwright (Chromium) e extrair dados de várias fontes,
por ordem de fiabilidade: JSON-LD (schema.org/Product), blobs JSON embebidos
(window.detailData / __INIT_DATA__), meta tags Open Graph e, por fim, heurísticas no HTML.
O parser é puro (`parse_alibaba_html`) para poder ser testado sem browser.

Otimizações: um único browser reutilizado em lotes, bloqueio de imagens/fontes/media
(só precisamos do HTML) e novas tentativas com espera em caso de falha.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
import time
from urllib.parse import urlparse

from ..config import Settings
from ..models import PriceRange, ProductImage, SourceProduct
from .base import BaseScraper, ScrapeError

log = logging.getLogger(__name__)

_PRODUCT_ID_RE = re.compile(r"_(\d{6,})\.html|/(\d{6,})\.html|productId=(\d{6,})")
_PRICE_RE = re.compile(
    r"(?:US\s?)?\$\s?(\d[\d,]*(?:\.\d+)?)(?:\s*[-–]\s*(?:US\s?)?\$?\s?(\d[\d,]*(?:\.\d+)?))?"
)
_MOQ_RE = re.compile(r"(?:Min\.?\s*order|minOrderQuantity\"?\s*[:=]\s*\"?|MOQ)\s*:?\s*\"?(\d[\d,]*)", re.I)
_ALICDN_IMG_RE = re.compile(r"https?://[a-z0-9.-]*alicdn\.com/[^\s\"'<>\\)]+?\.(?:jpe?g|png|webp)", re.I)
_SIZE_SUFFIX_RE = re.compile(
    r"(\.(?:jpe?g|png|webp))_\d{2,4}x\d{2,4}(?:q\d+)?(?:\.(?:jpe?g|png|webp))?$", re.I
)
_JSONLD_RE = re.compile(r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.S | re.I)
_META_RE = re.compile(r"<meta\s+(?:property|name)=[\"']([^\"']+)[\"']\s+content=[\"']([^\"']*)[\"']", re.I)
_META_RE_REV = re.compile(
    r"<meta\s+content=[\"']([^\"']*)[\"']\s+(?:property|name)=[\"']([^\"']+)[\"']", re.I
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_ATTR_JSON_RE = re.compile(r"\"attrName\"\s*:\s*\"([^\"]+)\"\s*,\s*\"attrValue\"\s*:\s*\"([^\"]*)\"")
_ATTR_TABLE_RE = re.compile(
    r"<(?:th|td|div|span)[^>]*class=[\"'][^\"']*(?:attr-name|attribute-name|left)[^\"']*[\"'][^>]*>\s*(.*?)\s*</(?:th|td|div|span)>"
    r"\s*<(?:td|div|span)[^>]*class=[\"'][^\"']*(?:attr-value|attribute-value|right)[^\"']*[\"'][^>]*>\s*(.*?)\s*</(?:td|div|span)>",
    re.S | re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_SUPPLIER_RE = re.compile(r"\"(?:companyName|supplierName|company_name)\"\s*:\s*\"([^\"]+)\"")
_CATEGORY_RE = re.compile(r"\"(?:categoryName|category_name)\"\s*:\s*\"([^\"]+)\"")
_BLOCKED_RESOURCES = {"image", "font", "media"}
_BLOCKED_HOSTS = ("google-analytics", "googletagmanager", "doubleclick", "facebook", "hotjar", "mmstat.com")


def _clean(text: str) -> str:
    text = _TAG_RE.sub(" ", text or "")
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_product_id(url: str) -> str:
    m = _PRODUCT_ID_RE.search(url)
    if m:
        return next(g for g in m.groups() if g)
    path = urlparse(url).path
    digits = re.findall(r"\d{6,}", path)
    return digits[-1] if digits else re.sub(r"\W+", "", path)[-12:] or "unknown"


def normalize_image_url(url: str) -> str:
    """Remove sufixos de tamanho (…_200x200.jpg / …_720x720q50.jpg) para obter a imagem original."""
    url = html_lib.unescape(url.strip())
    if url.startswith("//"):
        url = "https:" + url
    url = _SIZE_SUFFIX_RE.sub(r"\1", url)
    url = re.sub(r"\.(jpe?g|png|webp)_\.webp$", r".\1", url, flags=re.I)
    return url


def parse_price(text: str) -> PriceRange:
    pr = PriceRange(raw=text.strip()[:200])
    m = _PRICE_RE.search(text or "")
    if m:
        pr.min_usd = float(m.group(1).replace(",", ""))
        pr.max_usd = float(m.group(2).replace(",", "")) if m.group(2) else pr.min_usd
    mq = _MOQ_RE.search(text or "")
    if mq:
        pr.moq = int(mq.group(1).replace(",", ""))
    return pr


def _meta(html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in _META_RE.findall(html):
        out.setdefault(k.lower(), html_lib.unescape(v))
    for v, k in _META_RE_REV.findall(html):
        out.setdefault(k.lower(), html_lib.unescape(v))
    return out


def _jsonld_products(html: str) -> list[dict]:
    found: list[dict] = []
    for blob in _JSONLD_RE.findall(html):
        try:
            data = json.loads(blob.strip())
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            if "@graph" in item:
                items.extend(g for g in item["@graph"] if isinstance(g, dict))
                continue
            t = item.get("@type")
            if t == "Product" or (isinstance(t, list) and "Product" in t):
                found.append(item)
    return found


def _extract_detail_json(html: str) -> dict | None:
    """Tenta extrair `window.detailData = {...}` (ou variantes) como dict."""
    for key in ("window.detailData", "window.__INIT_DATA__", "window.__INITIAL_DATA__", "window.runParams"):
        idx = html.find(key)
        if idx < 0:
            continue
        start = html.find("{", idx)
        if start < 0:
            continue
        depth, i, in_str, esc = 0, start, False, False
        while i < len(html):
            ch = html[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(html[start : i + 1])
                        except json.JSONDecodeError:
                            break
            i += 1
    return None


def _walk(obj, key_pred, out: list, max_items: int = 500):
    """Percorre recursivamente um JSON e recolhe valores de chaves que satisfaçam `key_pred`."""
    if len(out) >= max_items:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if key_pred(k) and isinstance(v, (str, int, float)):
                out.append((k, v))
            else:
                _walk(v, key_pred, out, max_items)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, key_pred, out, max_items)


def parse_alibaba_html(html: str, url: str) -> SourceProduct:
    """Parser puro: transforma o HTML de uma página de produto Alibaba num `SourceProduct`."""
    meta = _meta(html)
    jsonld = _jsonld_products(html)
    detail = _extract_detail_json(html)

    # --- título -----------------------------------------------------------
    title = ""
    if jsonld:
        title = _clean(str(jsonld[0].get("name", "")))
    if not title and detail:
        vals: list = []
        _walk(detail, lambda k: k in ("productTitle", "subject", "title", "productName"), vals)
        title = next((_clean(str(v)) for _, v in vals if len(str(v)) > 8), "")
    if not title:
        title = meta.get("og:title") or ""
    if not title:
        m = _TITLE_RE.search(html)
        title = _clean(m.group(1)) if m else ""
    title = re.sub(r"\s*[-|]\s*(Buy|Alibaba\.com).*$", "", title, flags=re.I).strip()
    if not title:
        raise ScrapeError(
            "Não foi possível extrair o título do produto (página bloqueada ou layout desconhecido)."
        )

    # --- descrição --------------------------------------------------------
    description = ""
    if jsonld:
        description = _clean(str(jsonld[0].get("description", "")))
    if not description:
        description = _clean(meta.get("og:description") or meta.get("description") or "")

    # --- preço / MOQ ------------------------------------------------------
    price = PriceRange()
    if jsonld and isinstance(jsonld[0].get("offers"), (dict, list)):
        offers = jsonld[0]["offers"]
        offers = offers[0] if isinstance(offers, list) and offers else offers
        if isinstance(offers, dict):
            low = offers.get("lowPrice") or offers.get("price")
            high = offers.get("highPrice") or low
            try:
                price = PriceRange(
                    min_usd=float(low), max_usd=float(high), currency=offers.get("priceCurrency", "USD")
                )
            except (TypeError, ValueError):
                price = PriceRange()
    if price.min_usd is None and detail:
        vals = []
        _walk(
            detail,
            lambda k: k in ("price", "priceRange", "formatedPrice", "promotionPrice", "originalPrice"),
            vals,
        )
        for _, v in vals:
            p = parse_price(str(v))
            if p.min_usd is not None:
                price = p
                break
    if price.min_usd is None:
        p = parse_price(_clean(html[:400_000]))
        if p.min_usd is not None:
            price = p
    if price.moq is None:
        mq = _MOQ_RE.search(html)
        if mq:
            price.moq = int(mq.group(1).replace(",", ""))
    if detail and price.moq is None:
        vals = []
        _walk(detail, lambda k: k in ("minOrderQuantity", "moq"), vals)
        for _, v in vals:
            try:
                price.moq = int(str(v).replace(",", ""))
                break
            except ValueError:
                continue

    # --- imagens ----------------------------------------------------------
    image_urls: list[str] = []
    if jsonld:
        imgs = jsonld[0].get("image") or []
        image_urls += [imgs] if isinstance(imgs, str) else [i for i in imgs if isinstance(i, str)]
    if detail:
        vals = []
        _walk(
            detail, lambda k: k in ("imageUrl", "originalImageUrl", "bigImageUrl", "mainImage", "image"), vals
        )
        image_urls += [str(v) for _, v in vals if isinstance(v, str) and "alicdn" in v]
    if meta.get("og:image"):
        image_urls.append(meta["og:image"])
    image_urls += _ALICDN_IMG_RE.findall(html)

    seen: set[str] = set()
    images: list[ProductImage] = []
    for u in image_urls:
        n = normalize_image_url(u)
        if any(bad in n.lower() for bad in ("/icon", "logo", "avatar", "flag", "sprite", "loading", "/tps/")):
            continue
        if n in seen:
            continue
        seen.add(n)
        images.append(ProductImage(source_url=n))

    # --- atributos --------------------------------------------------------
    attributes: dict[str, str] = {}
    for k, v in _ATTR_JSON_RE.findall(html):
        attributes.setdefault(_clean(k), _clean(v))
    for k, v in _ATTR_TABLE_RE.findall(html):
        k2, v2 = _clean(k), _clean(v)
        if k2 and v2 and len(k2) < 60:
            attributes.setdefault(k2, v2)
    if jsonld:
        for prop in jsonld[0].get("additionalProperty", []) or []:
            if isinstance(prop, dict) and prop.get("name"):
                attributes.setdefault(_clean(prop["name"]), _clean(str(prop.get("value", ""))))
        if jsonld[0].get("brand"):
            b = jsonld[0]["brand"]
            attributes.setdefault("Brand", _clean(b.get("name", "") if isinstance(b, dict) else str(b)))

    supplier = ""
    ms = _SUPPLIER_RE.search(html)
    if ms:
        supplier = _clean(ms.group(1))
    category_path = [_clean(c) for c in _CATEGORY_RE.findall(html)[:5]]

    return SourceProduct(
        url=url,
        product_id=extract_product_id(url),
        title=title[:200],
        description=description[:5000],
        price=price,
        attributes=dict(list(attributes.items())[:40]),
        supplier=supplier,
        category_path=category_path,
        images=images[:24],
    )


class AlibabaScraper(BaseScraper):
    """Carrega páginas com um Chromium reutilizável (Playwright) e delega no parser puro."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._pw = None
        self._browser = None
        self._context = None

    # --- ciclo de vida do browser -------------------------------------------
    def _ensure_browser(self):
        if self._context is not None:
            return self._context
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:  # pragma: no cover
            raise ScrapeError(
                "Playwright não instalado: pip install playwright && playwright install chromium"
            ) from e
        self._pw = sync_playwright().start()
        launch_kw: dict = {"headless": self.settings.headless}
        if self.settings.chromium_path:
            launch_kw["executable_path"] = self.settings.chromium_path
        self._browser = self._pw.chromium.launch(**launch_kw)
        self._context = self._browser.new_context(
            user_agent=self.settings.user_agent,
            locale="en-US",
            viewport={"width": 1366, "height": 900},
        )
        # Só precisamos do HTML: bloquear imagens/fontes/media e trackers acelera 3-5x.
        self._context.route("**/*", self._route)
        return self._context

    @staticmethod
    def _route(route):
        req = route.request
        if req.resource_type in _BLOCKED_RESOURCES or any(h in req.url for h in _BLOCKED_HOSTS):
            return route.abort()
        return route.continue_()

    def close(self) -> None:
        for obj in (self._context, self._browser):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
        self._pw = self._browser = self._context = None

    # --- captação ---------------------------------------------------------------
    def _fetch_html_once(self, url: str) -> str:
        context = self._ensure_browser()
        page = context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=self.settings.scrape_timeout_ms)
            try:
                for _ in range(4):
                    page.mouse.wheel(0, 1500)
                    page.wait_for_timeout(250)
                page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass
            html = page.content()
            try:
                detail = page.evaluate("() => window.detailData ? JSON.stringify(window.detailData) : null")
                if detail:
                    html += f"<script>window.detailData = {detail}</script>"
            except Exception:
                pass
        finally:
            page.close()
        head = html.lower()[:20000]
        if ("captcha" in head or "punish" in head or "slide to verify" in head) and "product" not in head:
            raise ScrapeError("Alibaba devolveu um CAPTCHA. Tente com ABSOLUTLY_HEADLESS=false ou outro IP.")
        return html

    def fetch_html(self, url: str) -> str:
        attempts = max(1, self.settings.scrape_retries + 1)
        last: Exception | None = None
        for n in range(attempts):
            try:
                return self._fetch_html_once(url)
            except ScrapeError:
                raise
            except Exception as e:
                last = e
                if n < attempts - 1:
                    wait = 2 * (n + 1)
                    log.warning("Falha ao carregar %s (%s); nova tentativa em %ss", url, e, wait)
                    time.sleep(wait)
                    self.close()  # browser limpo na próxima tentativa
        raise ScrapeError(f"Não foi possível carregar {url}: {last}")

    def fetch(self, url: str) -> SourceProduct:
        return parse_alibaba_html(self.fetch_html(url), url)
