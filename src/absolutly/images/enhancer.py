"""Transforma fotografias de fornecedor em imagens de produto "de estúdio".

Passos (todos locais, sem serviços externos):
  1. Abrir e corrigir orientação EXIF; converter para RGBA.
  2. Remover fundo (rembg, se instalado) -> caso contrário, recorte automático de margens uniformes.
  3. Auto-contraste e balanço suave, nitidez (unsharp mask).
  4. Centrar o produto numa tela quadrada branca com margem e sombra suave (imagem "catálogo").
  5. Variante "hero": fundo em gradiente da marca para a landing page / capa do anúncio.
  6. Marca de água opcional (texto discreto no canto).
Saída: JPEG (OLX) + WebP em dois tamanhos (landing page, `srcset`).
Inclui deduplicação por hash percetual e processamento em paralelo.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from ..models import ProductImage

log = logging.getLogger(__name__)

WHITE = (255, 255, 255, 255)
_HERO_SUFFIX = "-hero"


def _load_rembg():
    try:
        from rembg import remove  # type: ignore

        return remove
    except Exception:
        return None


# ---------------------------------------------------------------- deduplicação
def average_hash(img: Image.Image, size: int = 8) -> str:
    """Hash percetual: 64 bits de forma (aHash em luminância) + 48 nibbles de cor (grelha 4x4 RGB, 16 níveis).

    A parte de cor distingue variantes do mesmo produto noutra cor (muito comuns no Alibaba),
    que um aHash só em luminância trataria como duplicados.
    """
    base = ImageOps.exif_transpose(img).convert("RGB")
    lum = bytes(base.convert("L").resize((size, size), Image.LANCZOS).tobytes())
    avg = sum(lum) / len(lum)
    shape = int("".join("1" if p > avg else "0" for p in lum), 2)
    color = "".join(f"{v >> 4:x}" for v in base.resize((4, 4), Image.LANCZOS).tobytes())  # 4x4 x RGB x 4 bits
    return f"{shape:0{size * size // 4}x}{color}"


def hash_distance(a: str, b: str, shape_hex: int = 16) -> tuple[int, int]:
    """(distância de Hamming da forma, soma das diferenças de nível de cor)."""
    shape = bin(int(a[:shape_hex], 16) ^ int(b[:shape_hex], 16)).count("1")
    color = sum(abs(int(x, 16) - int(y, 16)) for x, y in zip(a[shape_hex:], b[shape_hex:], strict=False))
    return shape, color


def hamming(a: str, b: str) -> int:
    return hash_distance(a, b)[0]


def dedupe_images(
    images: list[ProductImage], shape_threshold: int = 6, color_threshold: int = 12
) -> list[ProductImage]:
    """Marca como rejeitadas as imagens quase iguais a outra já aceite (ex.: mesma foto noutro tamanho)."""
    kept: list[str] = []
    for img in images:
        if not img.raw_path or not Path(img.raw_path).exists():
            continue
        if not img.phash:
            try:
                with Image.open(img.raw_path) as im:
                    img.phash = average_hash(im)
            except Exception as e:
                log.debug("hash de %s falhou: %s", img.raw_path, e)
                continue
        if any(
            (d := hash_distance(img.phash, h))[0] <= shape_threshold and d[1] <= color_threshold for h in kept
        ):
            img.rejected = True
            if "duplicada" not in img.issues:
                img.issues.append("duplicada")
        else:
            kept.append(img.phash)
    return images


# ---------------------------------------------------------------- melhoria
class ImageEnhancer:
    def __init__(
        self,
        size: int = 1200,
        use_rembg: bool = True,
        watermark_text: str = "",
        brand_colors: tuple[str, str] = ("#0f172a", "#1e3a8a"),
        workers: int = 4,
    ):
        self.size = size
        self.watermark_text = watermark_text
        self.brand_colors = brand_colors
        self.workers = max(1, workers)
        self._remove_bg = _load_rembg() if use_rembg else None
        if use_rembg and self._remove_bg is None:
            log.info("rembg não disponível: a usar recorte automático (pip install 'absolutly[rembg]').")
        self._gradient_cache: Image.Image | None = None

    # ------------------------------------------------------------------ util
    @staticmethod
    def _open(path: Path) -> Image.Image:
        img = Image.open(path)
        img = ImageOps.exif_transpose(img)
        return img.convert("RGBA")

    @staticmethod
    def autocrop_white(img: Image.Image, tolerance: int = 18) -> Image.Image:
        """Recorta margens (quase) brancas ou uniformes à volta do produto."""
        rgb = img.convert("RGB")
        corner = rgb.getpixel((0, 0))
        bg = Image.new("RGB", rgb.size, corner)
        diff = ImageChops.difference(rgb, bg).convert("L")
        diff = diff.point(lambda p: 255 if p > tolerance else 0)
        bbox = diff.getbbox()
        if bbox:
            pad = int(0.02 * max(img.size))
            bbox = (
                max(0, bbox[0] - pad),
                max(0, bbox[1] - pad),
                min(img.width, bbox[2] + pad),
                min(img.height, bbox[3] + pad),
            )
            return img.crop(bbox)
        return img

    def cutout(self, img: Image.Image) -> Image.Image:
        """Devolve o produto com fundo transparente (rembg) ou recortado ao conteúdo."""
        if self._remove_bg is not None:
            try:
                out = self._remove_bg(img)
                if isinstance(out, Image.Image):
                    out = out.convert("RGBA")
                    bbox = out.getchannel("A").getbbox()
                    if bbox and (bbox[2] - bbox[0]) > img.width * 0.15:
                        return out.crop(bbox)
            except Exception as e:
                log.warning("rembg falhou (%s); a usar recorte simples.", e)
        return self.autocrop_white(img)

    @staticmethod
    def tone(img: Image.Image) -> Image.Image:
        """Auto-contraste suave + nitidez, preservando o canal alfa."""
        alpha = img.getchannel("A")
        rgb = img.convert("RGB")
        rgb = ImageOps.autocontrast(rgb, cutoff=1)
        rgb = ImageEnhance.Color(rgb).enhance(1.08)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.05)
        rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.5, percent=90, threshold=3))
        out = rgb.convert("RGBA")
        out.putalpha(alpha)
        return out

    @staticmethod
    def _fit(img: Image.Image, box: int) -> Image.Image:
        img = img.copy()
        img.thumbnail((box, box), Image.LANCZOS)
        return img

    def _shadow(self, product: Image.Image, canvas_size: int) -> Image.Image:
        """Sombra suave por baixo do produto para dar profundidade de estúdio."""
        shadow = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        mask = product.getchannel("A")
        sh = Image.new("RGBA", product.size, (0, 0, 0, 90))
        sh.putalpha(mask.point(lambda a: int(a * 0.35)))
        x = (canvas_size - product.width) // 2
        y = (canvas_size - product.height) // 2 + int(canvas_size * 0.02)
        shadow.paste(sh, (x, y), sh)
        return shadow.filter(ImageFilter.GaussianBlur(canvas_size * 0.02))

    def compose_studio(self, product: Image.Image) -> Image.Image:
        """Tela quadrada branca, produto centrado com margem de 8% e sombra suave."""
        size = self.size
        product = self._fit(product, int(size * 0.84))
        canvas = Image.new("RGBA", (size, size), WHITE)
        if product.getchannel("A").getextrema()[0] < 255:  # há transparência -> sombra faz sentido
            canvas.alpha_composite(self._shadow(product, size))
        canvas.alpha_composite(product, ((size - product.width) // 2, (size - product.height) // 2))
        return canvas

    def _gradient(self, size: int) -> Image.Image:
        """Gradiente vertical entre as cores da marca (vetorizado: ~ms em vez de segundos)."""
        if self._gradient_cache is not None and self._gradient_cache.size == (size, size):
            return self._gradient_cache.copy()
        ramp = Image.linear_gradient("L").resize((size, size), Image.BILINEAR)  # 0 em cima -> 255 em baixo
        c1 = Image.new("RGB", (size, size), self.brand_colors[0])
        c2 = Image.new("RGB", (size, size), self.brand_colors[1])
        grad = Image.composite(c2, c1, ramp).convert("RGBA")
        self._gradient_cache = grad
        return grad.copy()

    def compose_hero(self, product: Image.Image) -> Image.Image:
        """Variante 'hero' com fundo em gradiente da marca e halo claro atrás do produto."""
        size = self.size
        canvas = self._gradient(size)
        halo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(halo)
        r = int(size * 0.36)
        cx, cy = size // 2, int(size * 0.52)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255, 70))
        halo = halo.filter(ImageFilter.GaussianBlur(size * 0.06))
        canvas.alpha_composite(halo)
        product = self._fit(product, int(size * 0.78))
        canvas.alpha_composite(self._shadow(product, size))
        canvas.alpha_composite(product, ((size - product.width) // 2, (size - product.height) // 2))
        return canvas

    def watermark(self, img: Image.Image) -> Image.Image:
        if not self.watermark_text:
            return img
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        font_size = max(14, img.width // 40)
        try:
            from PIL import ImageFont

            font = ImageFont.truetype("DejaVuSans.ttf", font_size)
        except Exception:
            font = None
        bbox = d.textbbox((0, 0), self.watermark_text, font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad = img.width // 50
        d.text(
            (img.width - w - pad, img.height - h - pad), self.watermark_text, fill=(0, 0, 0, 70), font=font
        )
        return Image.alpha_composite(img, layer)

    # ------------------------------------------------------------------ API
    def outputs(self, dest_dir: Path, stem: str) -> tuple[Path, Path]:
        return dest_dir / f"{stem}.jpg", dest_dir / f"{stem}{_HERO_SUFFIX}.jpg"

    def is_fresh(self, src: Path, dest_dir: Path, stem: str) -> bool:
        """True se as saídas já existem e são mais recentes do que a origem (cache)."""
        studio, hero = self.outputs(dest_dir, stem)
        try:
            return studio.stat().st_mtime >= src.stat().st_mtime and hero.exists()
        except OSError:
            return False

    def enhance_file(self, src: Path, dest_dir: Path, stem: str, force: bool = False) -> tuple[Path, Path]:
        """Gera <stem>.jpg (catálogo), <stem>-hero.jpg, <stem>.webp e <stem>-600.webp."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        studio_path, hero_path = self.outputs(dest_dir, stem)
        if not force and self.is_fresh(src, dest_dir, stem):
            return studio_path, hero_path

        img = self._open(src)
        product = self.tone(self.cutout(img))
        studio = self.watermark(self.compose_studio(product))
        hero = self.watermark(self.compose_hero(product))

        studio_rgb = studio.convert("RGB")
        studio_rgb.save(studio_path, "JPEG", quality=92, optimize=True, progressive=True)
        hero.convert("RGB").save(hero_path, "JPEG", quality=90, optimize=True, progressive=True)
        studio_rgb.save(dest_dir / f"{stem}.webp", "WEBP", quality=85, method=6)
        small = studio_rgb.copy()
        small.thumbnail((600, 600), Image.LANCZOS)
        small.save(dest_dir / f"{stem}-600.webp", "WEBP", quality=82, method=6)
        return studio_path, hero_path

    def enhance_many(
        self, jobs: list[tuple[Path, Path, str]], force: bool = False
    ) -> list[tuple[Path, Path] | Exception]:
        """Processa vários ficheiros em paralelo. Devolve (studio, hero) ou a exceção, por job."""

        def one(job):
            try:
                return self.enhance_file(*job, force=force)
            except Exception as e:
                return e

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            return list(pool.map(one, jobs))
