import json
import re
from pathlib import Path

from absolutly.images import ImageEnhancer
from absolutly.landing import LandingGenerator
from absolutly.landing.generator import format_eur


def test_format_eur():
    assert format_eur(1234.5) == "1.234,50 €"
    assert format_eur(None) == ""


def test_render_landing_index_sitemap(product, settings, tmp_path: Path):
    enh = ImageEnhancer(size=300, use_rembg=False)
    for n, img in enumerate(product.source.images):
        studio, hero = enh.enhance_file(Path(img.raw_path), tmp_path / "enh", f"{n:02d}")
        img.enhanced_path, img.hero_path = str(studio), str(hero)
    product.source.images[1].score = 9  # a segunda imagem passa a ser a capa

    gen = LandingGenerator(settings)
    page = gen.render(product)
    html = page.read_text(encoding="utf-8")

    assert page == settings.site_dir / product.slug / "index.html"
    assert product.landing_url == f"https://example.test/site/{product.slug}/"
    assert product.public_image_urls == [
        f"https://example.test/site/{product.slug}/img/01.jpg",
        f"https://example.test/site/{product.slug}/img/02.jpg",
    ]
    img_dir = settings.site_dir / product.slug / "img"
    assert (
        (img_dir / "hero.jpg").exists()
        and (img_dir / "01-600.webp").exists()
        and (img_dir / "01.webp").exists()
    )
    assert 'srcset="img/01-600.webp 600w, img/01.webp 1200w"' in html
    assert product.listing.title in html
    assert "wa.me/351910000000" in html
    assert 'lang="pt-PT"' in html
    ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S).group(1))
    assert ld["@type"] == "Product" and ld["offers"]["priceCurrency"] == "EUR" and ld["sku"] == product.slug

    idx = gen.render_index([product])
    assert product.slug in idx.read_text(encoding="utf-8")
    assert (settings.site_dir / ".nojekyll").exists()
    sitemap = (settings.site_dir / "sitemap.xml").read_text()
    assert product.landing_url in sitemap and "https://example.test/site/" in sitemap
    assert "Sitemap: https://example.test/site/sitemap.xml" in (settings.site_dir / "robots.txt").read_text()
