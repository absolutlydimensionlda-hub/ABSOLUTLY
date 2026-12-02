"""Gera a landing page estática de cada produto, o índice do catálogo, sitemap e robots.

Saída em `docs/<slug>/index.html` + `docs/<slug>/img/*` para publicação via GitHub Pages.
As imagens ficam com URL público (necessário para a OLX, que só aceita imagens por URL).
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..config import Settings
from ..models import Product

TEMPLATES = Path(__file__).parent / "templates"


def format_eur(value: float | None) -> str:
    if value is None:
        return ""
    s = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


class LandingGenerator:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.env = Environment(
            loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html", "j2"])
        )
        self.env.filters["urlencode"] = lambda s: quote(str(s))

    @property
    def base_url(self) -> str:
        return self.settings.site_base_url.rstrip("/")

    # ------------------------------------------------------------------
    def _copy_images(self, product: Product, out_dir: Path) -> list[dict]:
        img_dir = out_dir / "img"
        if img_dir.exists():
            shutil.rmtree(img_dir)
        img_dir.mkdir(parents=True)
        base = f"{self.base_url}/{product.slug}/img"
        out: list[dict] = []
        product.public_image_urls = []
        for n, img in enumerate(product.best_images[: self.settings.max_images]):
            src = Path(img.enhanced_path)  # type: ignore[arg-type]
            if not src.exists():
                continue
            name = f"{n + 1:02d}"
            shutil.copy2(src, img_dir / f"{name}.jpg")
            entry = {
                "src": f"img/{name}.jpg",
                "webp": f"img/{name}.jpg",
                "webp_small": f"img/{name}.jpg",
                "alt": img.alt or product.display_title,
            }
            for suffix, key in ((".webp", "webp"), ("-600.webp", "webp_small")):
                variant = src.with_name(src.stem + suffix)
                if variant.exists():
                    shutil.copy2(variant, img_dir / f"{name}{suffix}")
                    entry[key] = f"img/{name}{suffix}"
            if n == 0 and img.hero_path and Path(img.hero_path).exists():
                shutil.copy2(img.hero_path, img_dir / "hero.jpg")
            out.append(entry)
            product.public_image_urls.append(f"{base}/{name}.jpg")
        return out

    def _jsonld(self, product: Product, page_url: str) -> str:
        listing = product.listing
        data = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": listing.title if listing else product.source.title,
            "description": listing.short_description if listing else product.source.description[:300],
            "image": product.public_image_urls,
            "sku": product.slug,
            "brand": {"@type": "Brand", "name": self.settings.brand_name},
            "url": page_url,
        }
        if product.pricing.sale_price_eur:
            data["offers"] = {
                "@type": "Offer",
                "priceCurrency": "EUR",
                "price": f"{product.pricing.sale_price_eur:.2f}",
                "availability": "https://schema.org/InStock",
                "itemCondition": "https://schema.org/NewCondition",
                "url": page_url,
            }
        return json.dumps(data, ensure_ascii=False)

    def render(self, product: Product) -> Path:
        if product.listing is None:
            raise ValueError("O produto ainda não tem copy gerado (executa o passo 'analyze' primeiro).")
        out_dir = self.settings.site_dir / product.slug
        out_dir.mkdir(parents=True, exist_ok=True)
        page_url = f"{self.base_url}/{product.slug}/"
        images = self._copy_images(product, out_dir)
        hero_url = (
            f"{self.base_url}/{product.slug}/img/hero.jpg"
            if (out_dir / "img" / "hero.jpg").exists()
            else (product.public_image_urls[0] if product.public_image_urls else "")
        )

        wa = self.settings.whatsapp.lstrip("+")
        msg = quote(f"Olá! Tenho interesse em: {product.display_title} ({page_url})")
        whatsapp_url = f"https://wa.me/{wa}?text={msg}" if wa else ""
        olx = product.publications.get("olx")
        vsn = product.publications.get("vsn")

        html = self.env.get_template("landing.html.j2").render(
            listing=product.listing,
            brand=self.settings.brand_name,
            images=images,
            hero_url=hero_url,
            page_url=page_url,
            site_base_url=self.base_url,
            price=format_eur(product.pricing.sale_price_eur),
            whatsapp_url=whatsapp_url,
            olx_url=olx.url if olx and olx.url else "",
            vsn_url=vsn.url if vsn and vsn.url else "",
            contact_name=self.settings.contact_name,
            contact_phone=self.settings.contact_phone,
            contact_email=self.settings.contact_email,
            jsonld=self._jsonld(product, page_url),
            year=date.today().year,
        )
        path = out_dir / "index.html"
        path.write_text(html, encoding="utf-8")
        product.landing_path = str(path)
        product.landing_url = page_url
        return path

    def render_index(self, products: list[Product]) -> Path:
        site = self.settings.site_dir
        site.mkdir(parents=True, exist_ok=True)
        items, urls = [], [f"{self.base_url}/"]
        for p in products:
            if not p.landing_url:
                continue
            items.append(
                {
                    "url": f"{p.slug}/",
                    "title": p.display_title,
                    "price": format_eur(p.pricing.sale_price_eur),
                    "image": f"{p.slug}/img/01-600.webp"
                    if (site / p.slug / "img" / "01-600.webp").exists()
                    else f"{p.slug}/img/01.jpg",
                }
            )
            urls.append(p.landing_url)
        html = self.env.get_template("index.html.j2").render(
            brand=self.settings.brand_name, products=items, site_base_url=self.base_url
        )
        path = site / "index.html"
        path.write_text(html, encoding="utf-8")
        (site / ".nojekyll").touch()
        today = date.today().isoformat()
        sitemap = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        ]
        sitemap += [f"  <url><loc>{u}</loc><lastmod>{today}</lastmod></url>" for u in urls]
        sitemap.append("</urlset>")
        (site / "sitemap.xml").write_text("\n".join(sitemap), encoding="utf-8")
        (site / "robots.txt").write_text(
            f"User-agent: *\nAllow: /\nSitemap: {self.base_url}/sitemap.xml\n", encoding="utf-8"
        )
        return path
