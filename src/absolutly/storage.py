"""Persistência simples em disco: data/products/<slug>/product.json + imagens + relatórios."""

from __future__ import annotations

import json
from pathlib import Path

from slugify import slugify

from .models import Product, SourceProduct


class Workspace:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.products_dir = self.data_dir / "products"
        self.runs_dir = self.data_dir / "runs"
        self.products_dir.mkdir(parents=True, exist_ok=True)

    # --- caminhos -------------------------------------------------------
    def product_dir(self, slug: str) -> Path:
        d = self.products_dir / slug
        d.mkdir(parents=True, exist_ok=True)
        return d

    def raw_images_dir(self, slug: str) -> Path:
        d = self.product_dir(slug) / "images" / "raw"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def enhanced_images_dir(self, slug: str) -> Path:
        d = self.product_dir(slug) / "images" / "enhanced"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def product_file(self, slug: str) -> Path:
        return self.product_dir(slug) / "product.json"

    # --- CRUD -----------------------------------------------------------
    @staticmethod
    def make_slug(source: SourceProduct) -> str:
        base = slugify(source.title, max_length=60) or "produto"
        return f"{base}-{source.product_id[-6:]}" if source.product_id else base

    def new_product(self, source: SourceProduct) -> Product:
        slug = self.make_slug(source)
        existing = self.load(slug)
        if existing:
            # Mantém imagens já descarregadas/processadas quando o URL de origem coincide.
            known = {i.source_url: i for i in existing.source.images}
            source.images = [known.get(i.source_url, i) for i in source.images]
            existing.source = source
            return existing
        return Product(slug=slug, source=source)

    def save(self, product: Product) -> Path:
        path = self.product_file(product.slug)
        path.write_text(product.model_dump_json(indent=2), encoding="utf-8")
        return path

    def load(self, slug: str) -> Product | None:
        path = self.product_file(slug)
        if not path.exists():
            return None
        return Product.model_validate_json(path.read_text(encoding="utf-8"))

    def list_products(self) -> list[Product]:
        out: list[Product] = []
        for p in sorted(self.products_dir.glob("*/product.json")):
            try:
                out.append(Product.model_validate_json(p.read_text(encoding="utf-8")))
            except Exception:
                continue
        return out

    def find_by_url(self, url: str) -> Product | None:
        for p in self.list_products():
            if p.source.url == url:
                return p
        return None

    def write_json(self, slug: str, name: str, data: dict) -> Path:
        path = self.product_dir(slug) / name
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return path

    def write_run_report(self, name: str, data: dict) -> Path:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        path = self.runs_dir / f"{name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return path
