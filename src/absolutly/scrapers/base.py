from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from ..http import request_with_retry
from ..models import ProductImage, SourceProduct

log = logging.getLogger(__name__)


class ScrapeError(RuntimeError):
    pass


class BaseScraper(ABC):
    @abstractmethod
    def fetch(self, url: str) -> SourceProduct: ...

    def close(self) -> None:  # noqa: B027 - opcional
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def download_images(
        product: SourceProduct,
        dest: Path,
        headers: dict[str, str] | None = None,
        max_images: int = 8,
        workers: int = 4,
    ) -> SourceProduct:
        """Descarrega as imagens originais em paralelo para `dest` e preenche `raw_path`.

        Imagens já descarregadas (raw_path existente) não são pedidas outra vez.
        """
        dest.mkdir(parents=True, exist_ok=True)
        hdrs = {"User-Agent": "Mozilla/5.0", "Referer": product.url, **(headers or {})}
        candidates = product.images[: max_images * 2]

        def fetch_one(item: tuple[int, ProductImage]) -> ProductImage | None:
            idx, img = item
            if img.raw_path and Path(img.raw_path).exists():
                return img
            try:
                with httpx.Client(headers=hdrs, follow_redirects=True, timeout=30) as client:
                    r = request_with_retry(client, "GET", img.source_url, retries=2)
                if r.status_code >= 400:
                    return None
                ctype = r.headers.get("content-type", "")
                if not ctype.startswith("image/") or len(r.content) < 2048:
                    return None
                ext = ".png" if "png" in ctype else ".webp" if "webp" in ctype else ".jpg"
                path = dest / f"{idx:02d}{ext}"
                path.write_bytes(r.content)
                img.raw_path = str(path)
                return img
            except httpx.HTTPError as e:
                log.debug("imagem %s falhou: %s", img.source_url, e)
                return None

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = list(pool.map(fetch_one, enumerate(candidates)))
        product.images = [r for r in results if r is not None][:max_images]
        return product
