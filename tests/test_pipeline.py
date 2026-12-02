import json
from pathlib import Path

from absolutly.models import PublishStatus, SourceProduct
from absolutly.pipeline import Pipeline, PipelineOptions
from absolutly.scrapers.base import BaseScraper


class FakeScraper(BaseScraper):
    def __init__(self, source: SourceProduct):
        self.source = source
        self.fetches = 0
        self.closed = 0

    def fetch(self, url: str) -> SourceProduct:
        self.fetches += 1
        return self.source.model_copy(deep=True)

    def close(self) -> None:
        self.closed += 1

    @staticmethod
    def download_images(product, dest: Path, headers=None, max_images=8, workers=4):
        import shutil

        dest.mkdir(parents=True, exist_ok=True)
        for i, img in enumerate(product.images):
            target = dest / f"{i:02d}.jpg"
            if not target.exists():
                shutil.copy2(img.raw_path, target)
            img.raw_path = str(target)
        return product


def test_full_pipeline_dry_run_and_resume(source_product, settings):
    pipeline = Pipeline(settings)
    scraper = FakeScraper(source_product)
    opts = PipelineOptions(
        dry_run=True, use_ai=False, overrides={"price_eur": 24.9, "tags": ["casa"]}, scraper=scraper
    )
    events = []
    products = pipeline.run_many([source_product.url], opts, progress=lambda s, m: events.append(s))
    product = products[0]

    assert events == ["scrape", "analyze", "enhance", "landing", "publish", "done"]
    assert product.pricing.sale_price_eur == 24.9 and product.tags == ["casa"]
    assert len(product.best_images) == 2
    assert [t.step for t in product.timings] == ["scrape", "analyze", "enhance", "landing", "publish"]
    assert Path(product.landing_path).exists()
    assert (settings.site_dir / "index.html").exists() and (settings.site_dir / "sitemap.xml").exists()
    assert product.publications["olx"].status == PublishStatus.dry_run
    assert product.publications["vsn"].status == PublishStatus.dry_run
    assert scraper.closed == 0  # o scraper injetado é gerido por quem o passou

    pdir = settings.data_dir / "products" / product.slug
    assert (pdir / "product.json").exists() and (pdir / "analysis.json").exists()
    olx_payload = json.loads((pdir / "olx_payload.json").read_text())
    assert olx_payload["images"][0]["url"].startswith("https://example.test/site/")
    runs = list((settings.data_dir / "runs").glob("*.json"))
    assert len(runs) == 1 and json.loads(runs[0].read_text())["products"][0]["slug"] == product.slug

    # Retomar a partir de 'enhance' reutiliza o estado guardado: sem novo scrape nem reprocessamento
    events.clear()
    enhanced = Path(product.source.images[0].enhanced_path)
    mtime = enhanced.stat().st_mtime_ns
    opts2 = PipelineOptions(steps={"enhance", "landing"}, dry_run=True, use_ai=False, scraper=scraper)
    again = pipeline.run(source_product.url, opts2, progress=lambda s, m: events.append(s))
    assert events == ["enhance", "landing", "done"]
    assert again.slug == product.slug and scraper.fetches == 1
    assert enhanced.stat().st_mtime_ns == mtime


def test_rescrape_keeps_downloaded_images(source_product, settings):
    pipeline = Pipeline(settings)
    scraper = FakeScraper(source_product)
    opts = PipelineOptions(steps={"scrape"}, use_ai=False, scraper=scraper)
    first = pipeline.run(source_product.url, opts)
    raw0 = first.source.images[0].raw_path
    second = pipeline.run(source_product.url, opts)
    assert second.source.images[0].raw_path == raw0 and scraper.fetches == 2
