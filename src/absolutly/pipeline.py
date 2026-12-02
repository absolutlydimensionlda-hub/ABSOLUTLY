"""Orquestrador do fluxo completo.

    URL Alibaba -> scrape -> analyze (Claude: copy + triagem de fotos) -> enhance (imagens)
                -> landing (docs/) -> publish (OLX, VSN)

Cada passo é idempotente e o estado fica em data/products/<slug>/product.json, por isso o fluxo
pode ser retomado (`--from enhance`, por exemplo) sem repetir scraping, chamadas à IA ou
processamento de imagens. Cada execução grava um relatório com tempos em data/runs/.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .content import analyze_product, fallback_analysis
from .content.analyst import apply_assessments
from .images import ImageEnhancer, dedupe_images
from .landing import LandingGenerator
from .models import Product, PublishResult, SourceProduct, StepTiming
from .pricing import compute_pricing
from .publishers import OLXPublisher, VSNPublisher
from .scrapers import AlibabaScraper
from .scrapers.base import BaseScraper
from .storage import Workspace

log = logging.getLogger(__name__)

STEPS = ("scrape", "analyze", "enhance", "landing", "publish_olx", "publish_vsn")
Progress = Callable[[str, str], None]


@dataclass
class PipelineOptions:
    steps: set[str] = field(default_factory=lambda: set(STEPS))
    dry_run: bool = False  # publicadores só geram payload
    use_ai: bool = True  # copy + triagem com Claude
    force: bool = False  # reprocessar imagens mesmo que já existam
    overrides: dict = field(
        default_factory=dict
    )  # price_eur, olx_category_id, olx_attributes, tags, contact_*
    scraper: BaseScraper | None = None  # injeção para testes / reutilização em lote


class Pipeline:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()
        self.ws = Workspace(self.settings.data_dir)
        self.enhancer = ImageEnhancer(
            size=self.settings.image_size,
            use_rembg=self.settings.use_rembg,
            watermark_text=self.settings.watermark_text,
            workers=self.settings.workers,
        )
        self.landing = LandingGenerator(self.settings)
        self.olx = OLXPublisher(
            self.settings.olx,
            contact_name=self.settings.contact_name,
            contact_phone=self.settings.contact_phone,
        )
        self.vsn = VSNPublisher(self.settings.vsn)

    # ------------------------------------------------------------ passos
    def step_scrape(self, url: str, opts: PipelineOptions) -> Product:
        scraper = opts.scraper or AlibabaScraper(self.settings)
        try:
            source: SourceProduct = scraper.fetch(url)
        finally:
            if opts.scraper is None:
                scraper.close()
        product = self.ws.new_product(source)
        product.overrides.update(opts.overrides)
        if opts.overrides.get("tags"):
            product.tags = list(opts.overrides["tags"])
        scraper.download_images(
            product.source,
            self.ws.raw_images_dir(product.slug),
            headers={"User-Agent": self.settings.user_agent},
            max_images=self.settings.max_images,
            workers=self.settings.workers,
        )
        dedupe_images(product.source.images)
        product.pricing = compute_pricing(
            product.source.price, self.settings, opts.overrides.get("price_eur")
        )
        self.ws.save(product)
        kept = len(product.usable_images)
        log.info(
            "[%s] captado: %d imagens (%d únicas), preço %s",
            product.slug,
            len(product.source.images),
            kept,
            product.pricing.sale_price_eur,
        )
        return product

    def step_analyze(self, product: Product, opts: PipelineOptions) -> Product:
        if opts.overrides.get("price_eur") or product.pricing.sale_price_eur is None:
            product.pricing = compute_pricing(
                product.source.price, self.settings, opts.overrides.get("price_eur")
            )
        images = product.usable_images
        if opts.use_ai:
            analysis = analyze_product(product.source, product.pricing, self.settings, images)
        else:
            analysis = fallback_analysis(product.source, images)
        product.listing = analysis.listing
        apply_assessments(images, analysis)
        self.ws.write_json(product.slug, "analysis.json", analysis.model_dump())
        self.ws.save(product)
        return product

    def step_enhance(self, product: Product, opts: PipelineOptions) -> Product:
        dest = self.ws.enhanced_images_dir(product.slug)
        jobs, targets = [], []
        for n, img in enumerate(product.source.images):
            if img.rejected or not img.raw_path or not Path(img.raw_path).exists():
                continue
            jobs.append((Path(img.raw_path), dest, f"{n:02d}"))
            targets.append(img)
        for img, result in zip(targets, self.enhancer.enhance_many(jobs, force=opts.force), strict=True):
            if isinstance(result, Exception):
                log.warning("[%s] imagem %s ignorada: %s", product.slug, img.raw_path, result)
                img.issues.append(f"enhance_failed: {result}")
                img.rejected = True
            else:
                img.enhanced_path, img.hero_path = str(result[0]), str(result[1])
        self.ws.save(product)
        return product

    def step_landing(self, product: Product, opts: PipelineOptions) -> Product:
        if product.listing is None:
            product = self.step_analyze(product, opts)
        self.landing.render(product)
        self.landing.render_index(self._merge_current(product))
        self.ws.save(product)
        return product

    def _merge_current(self, product: Product) -> list[Product]:
        products = [p for p in self.ws.list_products() if p.slug != product.slug]
        return [*products, product]

    def step_publish(
        self, product: Product, opts: PipelineOptions, channels: tuple[str, ...]
    ) -> dict[str, PublishResult]:
        results: dict[str, PublishResult] = {}
        if "publish_olx" in channels:
            results["olx"] = self.olx.publish(product, dry_run=opts.dry_run)
            self.ws.write_json(product.slug, "olx_payload.json", results["olx"].payload or {})
        if "publish_vsn" in channels:
            results["vsn"] = self.vsn.publish(product, dry_run=opts.dry_run)
            self.ws.write_json(product.slug, "vsn_payload.json", results["vsn"].payload or {})
        if results and product.landing_path and any(r.url for r in results.values()):
            self.landing.render(product)  # atualiza os botões "Comprar na OLX / loja"
        self.ws.save(product)
        return results

    # ------------------------------------------------------------ fluxo
    def run(self, url: str, opts: PipelineOptions | None = None, progress: Progress | None = None) -> Product:
        opts = opts or PipelineOptions()
        say = progress or (lambda step, msg: log.info("%s: %s", step, msg))
        timings: list[StepTiming] = []

        def timed(step: str, msg: str, fn):
            say(step, msg)
            t0 = time.perf_counter()
            try:
                out = fn()
            except Exception as e:
                timings.append(
                    StepTiming(step=step, seconds=round(time.perf_counter() - t0, 2), ok=False, note=str(e))
                )
                raise
            timings.append(StepTiming(step=step, seconds=round(time.perf_counter() - t0, 2)))
            return out

        product = self.ws.find_by_url(url)
        if "scrape" in opts.steps or product is None:
            product = timed("scrape", f"a captar {url}", lambda: self.step_scrape(url, opts))
        else:
            product.overrides.update(opts.overrides)

        if "analyze" in opts.steps:
            n = len(product.usable_images)
            product = timed(
                "analyze",
                f"copy PT-PT + triagem de {n} fotos" + ("" if opts.use_ai else " (sem IA)"),
                lambda: self.step_analyze(product, opts),
            )
        if "enhance" in opts.steps:
            n = len(product.usable_images)
            product = timed("enhance", f"a melhorar {n} fotos", lambda: self.step_enhance(product, opts))
        if "landing" in opts.steps:
            product = timed("landing", "a gerar landing page", lambda: self.step_landing(product, opts))
        channels = tuple(s for s in ("publish_olx", "publish_vsn") if s in opts.steps)
        if channels:
            label = ", ".join(c.split("_")[1].upper() for c in channels) + (
                " (dry-run)" if opts.dry_run else ""
            )
            timed("publish", f"a publicar em {label}", lambda: self.step_publish(product, opts, channels))

        product.timings = timings
        self.ws.save(product)
        total = sum(t.seconds for t in timings)
        say("done", f"{product.slug} -> {product.landing_url or '(sem landing)'} [{total:.1f}s]")
        return product

    def run_many(
        self,
        urls: list[str],
        opts: PipelineOptions | None = None,
        progress: Progress | None = None,
        per_url_overrides: dict[str, dict] | None = None,
    ) -> list[Product]:
        """Lote: um único browser para todos os URLs e relatório final em data/runs/."""
        opts = opts or PipelineOptions()
        started = datetime.now(timezone.utc)
        out: list[Product] = []
        failures: list[dict] = []
        scraper = opts.scraper or AlibabaScraper(self.settings)
        try:
            for url in urls:
                o = PipelineOptions(
                    steps=set(opts.steps),
                    dry_run=opts.dry_run,
                    use_ai=opts.use_ai,
                    force=opts.force,
                    overrides={**opts.overrides, **(per_url_overrides or {}).get(url, {})},
                    scraper=scraper,
                )
                try:
                    out.append(self.run(url, o, progress))
                except Exception as e:
                    log.error("Falhou %s: %s", url, e)
                    failures.append({"url": url, "error": str(e)})
                    if progress:
                        progress("error", f"{url}: {e}")
        finally:
            if opts.scraper is None:
                scraper.close()
        self.ws.write_run_report(
            started.strftime("%Y%m%dT%H%M%SZ"),
            {
                "started": started,
                "finished": datetime.now(timezone.utc),
                "steps": sorted(opts.steps),
                "dry_run": opts.dry_run,
                "use_ai": opts.use_ai,
                "products": [
                    {
                        "slug": p.slug,
                        "url": p.source.url,
                        "landing_url": p.landing_url,
                        "price_eur": p.pricing.sale_price_eur,
                        "images": len(p.best_images),
                        "timings": [t.model_dump() for t in p.timings],
                        "publications": {k: v.status.value for k, v in p.publications.items()},
                    }
                    for p in out
                ],
                "failures": failures,
            },
        )
        return out
