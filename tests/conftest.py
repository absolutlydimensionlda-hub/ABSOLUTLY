from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from absolutly.config import OLXSettings, Settings, VSNSettings
from absolutly.content import fallback_listing_copy
from absolutly.models import PriceRange, Product, ProductImage, SourceProduct
from absolutly.pricing import compute_pricing

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        site_dir=tmp_path / "docs",
        site_base_url="https://example.test/site",
        contact_name="Loja Teste",
        contact_phone="+351910000000",
        contact_email="loja@example.test",
        whatsapp="351910000000",
        use_rembg=False,
        image_size=400,
        workers=2,
        olx=OLXSettings(
            _env_file=None,
            client_id="cid",
            client_secret="sec",
            city_id=1234,
            default_category_id=99,
            token_cache=tmp_path / "tok.json",
        ),
        vsn=VSNSettings(_env_file=None, api_url="https://vsn.example.test/api/products", api_token="t0k"),
    )


def make_photo(path: Path, size=(640, 480), color=(200, 40, 40)) -> Path:
    """Foto sintética: fundo branco com um 'produto' colorido ao centro."""
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    w, h = size
    d.rounded_rectangle((w * 0.3, h * 0.2, w * 0.7, h * 0.85), radius=30, fill=color)
    d.ellipse((w * 0.42, h * 0.1, w * 0.58, h * 0.25), fill=(30, 30, 30))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=90)
    return path


@pytest.fixture
def source_product(tmp_path: Path) -> SourceProduct:
    raw = tmp_path / "raw"
    imgs = []
    for i, color in enumerate([(200, 40, 40), (40, 120, 200)]):
        p = make_photo(raw / f"{i:02d}.jpg", color=color)
        imgs.append(ProductImage(source_url=f"https://sc04.alicdn.com/kf/img{i}.jpg", raw_path=str(p)))
    return SourceProduct(
        url="https://www.alibaba.com/product-detail/Bottle_1600123456789.html",
        product_id="1600123456789",
        title="Stainless Steel Insulated Water Bottle 500ml",
        description="Keeps drinks cold 24h and hot 12h. BPA free.",
        price=PriceRange(min_usd=2.10, max_usd=3.40, moq=50),
        attributes={"Material": "Stainless Steel 304", "Capacity": "500ml"},
        images=imgs,
    )


@pytest.fixture
def product(source_product: SourceProduct, settings: Settings) -> Product:
    p = Product(slug="garrafa-termica-456789", source=source_product)
    p.pricing = compute_pricing(source_product.price, settings)
    p.listing = fallback_listing_copy(source_product)
    return p
