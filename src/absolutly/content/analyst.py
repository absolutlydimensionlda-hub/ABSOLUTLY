"""Uma única chamada ao Claude por produto: copy de venda em PT-PT + triagem das fotos originais.

Juntar as duas tarefas numa chamada poupa uma ida à API, dá ao copywriter contexto visual
(o texto fica fiel ao que as fotos mostram) e permite descartar fotos más ANTES do
processamento de imagem (menos trabalho de CPU). As fotos são reduzidas antes do envio.
"""

from __future__ import annotations

import base64
import html
import io
import logging
import re
from pathlib import Path

from PIL import Image, ImageOps

from ..config import Settings
from ..models import ImageAssessment, ListingCopy, Pricing, ProductAnalysis, ProductImage, SourceProduct

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """És um copywriter sénior de e-commerce em Portugal e um editor de fotografia de produto.
Escreves exclusivamente em português europeu (PT-PT), com ortografia do Acordo Ortográfico, sem brasileirismos
("telemóvel", não "celular"; "ecrã", não "tela").

Recebes dados em bruto de um produto captado num fornecedor grossista (texto em inglês, atributos técnicos,
por vezes redundantes) e as fotografias originais do fornecedor. O produto vai ser vendido a consumidores
finais em Portugal, uma unidade de cada vez, por uma pequena empresa. Não menciones o fornecedor, o Alibaba,
a China, quantidades mínimas de encomenda, preços grossistas nem "OEM/ODM". Não inventes certificações,
garantias ou características que não estejam nos dados ou visíveis nas fotos.

Tarefa 1 — copy (campo `listing`), para landing page e anúncios de marketplace (OLX):
- Título comercial claro, com benefício e palavra-chave de pesquisa, máx. 70 caracteres.
- Benefícios concretos antes de características. Frases curtas. Sem emojis. Sem promessas exageradas.
- description_html: HTML simples (<p>, <ul>, <li>, <strong>), 150-350 palavras, com secção "Características".
- olx_description: texto simples (sem HTML), 300-1500 caracteres, terminar com convite ao contacto.
- specs: normaliza os atributos para PT (chaves curtas: Material, Dimensões, Cor, Peso, Potência, ...).
- seo_keywords: 5-10 termos que um português pesquisaria.
- category_hint: categoria OLX mais provável em PT, no formato "Pai > Filho".
- condition: "new" salvo indicação em contrário.

Tarefa 2 — triagem das fotos (campo `images`, uma entrada por foto, pelo índice enviado):
- score 0-10 como fotografia de e-commerce (nitidez, enquadramento, fundo, apelo).
- alt em PT-PT (máx. 12 palavras).
- issues: watermark, texto_chines, logotipo_fornecedor, desfocada, duplicada, nao_e_o_produto,
  tabela_tamanhos.
- keep=false para fotos que não devem ser usadas (não é o produto, tabela de tamanhos, muito texto,
  logótipo de fornecedor em destaque, qualidade muito baixa). Mantém pelo menos uma foto.
- hero_index: a melhor foto para capa (produto inteiro, limpo, bem iluminado).
"""


def _product_brief(source: SourceProduct, pricing: Pricing, settings: Settings) -> str:
    attrs = "\n".join(f"- {k}: {v}" for k, v in source.attributes.items())
    price = f"{pricing.sale_price_eur:.2f} EUR" if pricing.sale_price_eur else "a definir"
    return (
        f"Marca vendedora: {settings.brand_name}\n"
        f"Preço de venda ao público: {price}\n"
        f"Título original: {source.title}\n"
        f"Descrição original: {source.description[:3000]}\n"
        f"Categoria (origem): {' > '.join(source.category_path) or 'desconhecida'}\n"
        f"Atributos:\n{attrs or '- (nenhum)'}\n"
    )


def _downscaled_jpeg_b64(path: Path, max_px: int) -> str:
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((max_px, max_px), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
    return base64.standard_b64encode(buf.getvalue()).decode()


def _image_blocks(images: list[ProductImage], max_px: int) -> list[dict]:
    blocks: list[dict] = []
    for idx, img in enumerate(images):
        try:
            data = _downscaled_jpeg_b64(Path(img.raw_path), max_px)  # type: ignore[arg-type]
        except Exception as e:
            log.debug("imagem %s não enviada: %s", img.raw_path, e)
            continue
        blocks.append({"type": "text", "text": f"Foto {idx}:"})
        blocks.append(
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}
        )
    return blocks


def analyze_product(
    source: SourceProduct, pricing: Pricing, settings: Settings, images: list[ProductImage] | None = None
) -> ProductAnalysis:
    """Chama o Claude (structured output). Em caso de erro, devolve o fallback determinístico."""
    try:
        import anthropic
    except ImportError:  # pragma: no cover
        return fallback_analysis(source, images or [])

    imgs = [i for i in (images or []) if i.raw_path and Path(i.raw_path).exists()][:12]
    content: list[dict] = _image_blocks(imgs, settings.ai_image_max_px)
    content.append(
        {
            "type": "text",
            "text": _product_brief(source, pricing, settings)
            + f"\nFotos enviadas: {len(imgs)} (índices 0-{max(0, len(imgs) - 1)}).",
        }
    )
    try:
        client = anthropic.Anthropic()
        response = client.messages.parse(
            model=settings.claude_model,
            max_tokens=settings.claude_max_tokens,
            thinking={"type": "adaptive"},
            output_config={"effort": settings.claude_effort},
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
            output_format=ProductAnalysis,
        )
    except (anthropic.AnthropicError, TypeError) as e:  # chave em falta (TypeError) ou erro de API
        log.warning("Claude indisponível (%s); a usar análise de fallback.", e)
        return fallback_analysis(source, imgs)

    if response.stop_reason == "refusal" or response.parsed_output is None:
        log.warning("Claude recusou/não devolveu análise; a usar fallback.")
        return fallback_analysis(source, imgs)

    analysis: ProductAnalysis = response.parsed_output
    listing = analysis.listing
    listing.title = listing.title[:70].strip()
    listing.olx_title = listing.olx_title[:70].strip()
    listing.olx_description = listing.olx_description[:1500].strip()
    return analysis


def apply_assessments(images: list[ProductImage], analysis: ProductAnalysis) -> list[ProductImage]:
    """Escreve score/alt/issues/rejected nas imagens a partir da triagem (índices = ordem enviada)."""
    by_index = {a.index: a for a in analysis.images}
    for idx, img in enumerate(images):
        a = by_index.get(idx)
        if not a:
            continue
        img.score = float(a.score) + (1.0 if idx == analysis.hero_index else 0.0)
        img.alt = a.alt
        img.issues = sorted(set(img.issues) | set(a.issues))
        img.rejected = img.rejected or not a.keep
    if images and all(i.rejected for i in images):  # nunca ficar sem fotos
        best = max(images, key=lambda i: i.score or 0)
        best.rejected = False
    return images


def fallback_listing_copy(source: SourceProduct) -> ListingCopy:
    """Copy determinística (sem IA) para testes e para quando a API não está disponível."""
    title = re.sub(r"\s+", " ", source.title).strip()[:70]
    desc = source.description.strip() or title
    bullets = [f"{k}: {v}" for k, v in list(source.attributes.items())[:5]] or ["Entrega em todo o país"]
    specs = dict(list(source.attributes.items())[:12])
    esc = html.escape
    description_html = (
        f"<p>{esc(desc[:600])}</p>"
        "<p><strong>Características</strong></p><ul>"
        + "".join(f"<li>{esc(b)}</li>" for b in bullets)
        + "</ul>"
    )
    plain = (
        f"{title}\n\n{desc[:900]}\n\n"
        + "\n".join(f"- {b}" for b in bullets)
        + "\n\nContacte-nos para mais informações."
    )
    return ListingCopy(
        title=title,
        subtitle="Qualidade a um preço justo, com entrega em Portugal",
        short_description=desc[:160],
        description_html=description_html,
        bullets=bullets,
        specs=specs,
        seo_keywords=[w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", title)][:8],
        olx_title=title,
        olx_description=plain[:1500],
        category_hint="",
        condition="new",
    )


def fallback_analysis(source: SourceProduct, images: list[ProductImage]) -> ProductAnalysis:
    return ProductAnalysis(
        listing=fallback_listing_copy(source),
        images=[
            ImageAssessment(index=i, score=5.0, alt=source.title[:80], keep=True) for i in range(len(images))
        ],
        hero_index=0,
    )
