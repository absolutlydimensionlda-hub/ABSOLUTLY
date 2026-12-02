import os
import time
from pathlib import Path

from PIL import Image

from absolutly.images import ImageEnhancer, average_hash, dedupe_images
from absolutly.models import ProductImage
from tests.conftest import make_photo


def test_enhance_file_produces_square_studio_hero_and_webp_variants(tmp_path: Path):
    src = make_photo(tmp_path / "raw.jpg", size=(800, 500))
    enh = ImageEnhancer(size=600, use_rembg=False, watermark_text="Loja Teste")
    studio, hero = enh.enhance_file(src, tmp_path / "out", "00")

    assert studio.exists() and hero.exists()
    assert (tmp_path / "out" / "00.webp").exists() and (tmp_path / "out" / "00-600.webp").exists()
    s = Image.open(studio)
    assert s.size == (600, 600) and s.mode == "RGB"
    assert s.getpixel((5, 5)) == (255, 255, 255)  # tela branca
    cx = s.getpixel((300, 330))
    assert cx[0] > 150 and cx[1] < 120  # vermelho do produto ao centro
    h = Image.open(hero)
    assert h.size == (600, 600)
    assert h.getpixel((5, 5)) != (255, 255, 255)  # gradiente
    assert h.getpixel((5, 5)) != h.getpixel((5, 595))  # gradiente vertical real


def test_enhance_is_cached_until_forced(tmp_path: Path):
    src = make_photo(tmp_path / "raw.jpg")
    enh = ImageEnhancer(size=200, use_rembg=False)
    studio, _ = enh.enhance_file(src, tmp_path / "out", "00")
    first = studio.stat().st_mtime_ns
    time.sleep(0.01)
    enh.enhance_file(src, tmp_path / "out", "00")
    assert studio.stat().st_mtime_ns == first  # não reprocessou
    enh.enhance_file(src, tmp_path / "out", "00", force=True)
    assert studio.stat().st_mtime_ns > first
    # origem mais recente -> reprocessa
    os.utime(src, None)
    time.sleep(0.01)
    before = studio.stat().st_mtime_ns
    enh.enhance_file(src, tmp_path / "out", "00")
    assert studio.stat().st_mtime_ns > before


def test_enhance_many_runs_in_parallel_and_reports_errors(tmp_path: Path):
    good = make_photo(tmp_path / "a.jpg")
    bad = tmp_path / "b.jpg"
    bad.write_bytes(b"not an image")
    enh = ImageEnhancer(size=200, use_rembg=False, workers=2)
    results = enh.enhance_many([(good, tmp_path / "out", "a"), (bad, tmp_path / "out", "b")])
    assert isinstance(results[0], tuple) and results[0][0].exists()
    assert isinstance(results[1], Exception)


def test_autocrop_removes_white_margins():
    img = Image.new("RGBA", (400, 400), (255, 255, 255, 255))
    for x in range(150, 250):
        for y in range(100, 300):
            img.putpixel((x, y), (10, 10, 200, 255))
    cropped = ImageEnhancer.autocrop_white(img)
    assert 100 <= cropped.width < 140 and 200 <= cropped.height < 240


def test_dedupe_marks_resized_copies_as_duplicates(tmp_path: Path):
    a = make_photo(tmp_path / "a.jpg", size=(800, 600))
    Image.open(a).resize((400, 300)).save(tmp_path / "a_small.jpg", "JPEG", quality=70)
    b = make_photo(tmp_path / "b.jpg", size=(800, 600), color=(20, 200, 60))
    imgs = [
        ProductImage(source_url="a", raw_path=str(a)),
        ProductImage(source_url="a2", raw_path=str(tmp_path / "a_small.jpg")),
        ProductImage(source_url="b", raw_path=str(b)),
    ]
    dedupe_images(imgs)
    assert [i.rejected for i in imgs] == [False, True, False]
    assert "duplicada" in imgs[1].issues
    assert average_hash(Image.open(a)) == imgs[0].phash
