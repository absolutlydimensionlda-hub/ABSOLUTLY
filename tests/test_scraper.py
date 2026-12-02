from absolutly.scrapers.alibaba import (
    extract_product_id,
    normalize_image_url,
    parse_alibaba_html,
    parse_price,
)
from tests.conftest import FIXTURES


def test_parse_fixture_page():
    html = (FIXTURES / "alibaba_product.html").read_text()
    url = "https://www.alibaba.com/product-detail/Water-Bottle_1600987654321.html"
    p = parse_alibaba_html(html, url)

    assert p.product_id == "1600987654321"
    assert p.title.startswith("Stainless Steel Insulated Water Bottle")
    assert "Alibaba" not in p.title
    assert p.price.min_usd == 2.10 and p.price.max_usd == 3.40
    assert p.price.moq == 50
    assert p.attributes["Material"] == "Stainless Steel 304"
    assert p.attributes["Capacity"] == "500ml"
    assert p.attributes["Weight"] == "280g"
    assert p.supplier == "Yongkang Bottle Co., Ltd."

    urls = [i.source_url for i in p.images]
    assert "https://sc04.alicdn.com/kf/Habc123_main.jpg" in urls  # sufixo de tamanho removido
    assert "https://sc04.alicdn.com/kf/Hghi789_lifestyle.jpg" in urls
    assert len(urls) == len(set(urls))  # sem duplicados
    assert not any("icon" in u for u in urls)  # ícones filtrados


def test_normalize_image_url():
    assert (
        normalize_image_url("//sc04.alicdn.com/kf/H1.jpg_720x720q50.jpg")
        == "https://sc04.alicdn.com/kf/H1.jpg"
    )
    assert (
        normalize_image_url("https://sc04.alicdn.com/kf/H1.png_200x200.png")
        == "https://sc04.alicdn.com/kf/H1.png"
    )
    assert normalize_image_url("https://sc04.alicdn.com/kf/H1.jpg") == "https://sc04.alicdn.com/kf/H1.jpg"


def test_parse_price_variants():
    assert parse_price("US $1,200.50 - $1,500.00").min_usd == 1200.5
    assert parse_price("$0.99").max_usd == 0.99
    assert parse_price("Min. order: 1,000 pieces").moq == 1000
    assert parse_price("sem preço").min_usd is None


def test_extract_product_id():
    assert extract_product_id("https://www.alibaba.com/product-detail/x_1600123.html") == "1600123"
    assert extract_product_id("https://www.alibaba.com/product-detail/1600124.html") == "1600124"
    assert extract_product_id("https://m.alibaba.com/product/1600125.html?x=1") == "1600125"
