"""Modelos de dados partilhados por todas as etapas do fluxo."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PriceRange(BaseModel):
    min_usd: float | None = None
    max_usd: float | None = None
    currency: str = "USD"
    moq: int | None = None  # quantidade mínima de encomenda
    raw: str = ""


class ProductImage(BaseModel):
    source_url: str
    raw_path: str | None = None
    enhanced_path: str | None = None
    hero_path: str | None = None
    phash: str = ""  # hash percetual para deduplicação
    alt: str = ""
    score: float | None = None  # atribuído pela triagem (0-10)
    issues: list[str] = Field(default_factory=list)
    rejected: bool = False  # excluída da landing page / anúncios


class SourceProduct(BaseModel):
    """Produto tal como foi captado no Alibaba."""

    url: str
    product_id: str
    title: str
    description: str = ""
    price: PriceRange = Field(default_factory=PriceRange)
    attributes: dict[str, str] = Field(default_factory=dict)
    supplier: str = ""
    category_path: list[str] = Field(default_factory=list)
    images: list[ProductImage] = Field(default_factory=list)
    scraped_at: datetime = Field(default_factory=utcnow)


class ListingCopy(BaseModel):
    """Copy de venda gerado (PT-PT) e pronto para landing page e marketplaces."""

    title: str = Field(description="Título comercial apelativo, máx. 70 caracteres")
    subtitle: str = Field(description="Sub-título / promessa principal, uma frase")
    short_description: str = Field(description="Resumo de 1-2 frases para cartões e meta description")
    description_html: str = Field(description="Descrição longa em HTML simples (p, ul, li, strong)")
    bullets: list[str] = Field(description="3-6 benefícios concretos, frases curtas")
    specs: dict[str, str] = Field(default_factory=dict, description="Especificações normalizadas em PT")
    seo_keywords: list[str] = Field(default_factory=list)
    olx_title: str = Field(description="Título para a OLX, máx. 70 caracteres, sem emojis")
    olx_description: str = Field(
        description="Descrição em texto simples para a OLX (sem HTML), 300-1500 caracteres"
    )
    category_hint: str = Field(
        default="", description="Categoria sugerida em PT, ex.: 'Casa e Jardim > Cozinha'"
    )
    condition: str = Field(default="new", description="new | used")
    cta: str = Field(default="Peça já o seu", description="Texto do botão principal")


class ImageAssessment(BaseModel):
    index: int = Field(description="Índice da imagem (0-based, pela ordem em que foi enviada)")
    score: float = Field(description="Qualidade comercial 0-10: nitidez, enquadramento, fundo, apelo")
    alt: str = Field(description="Texto alternativo curto em PT-PT descrevendo o produto na imagem")
    issues: list[str] = Field(
        default_factory=list,
        description=(
            "Problemas: watermark, texto_chines, logotipo_fornecedor, desfocada, duplicada, "
            "nao_e_o_produto, tabela_tamanhos"
        ),
    )
    keep: bool = Field(description="true se a imagem deve ser usada na venda")


class ProductAnalysis(BaseModel):
    """Resultado de UMA chamada ao Claude: copy + triagem das fotos originais."""

    listing: ListingCopy
    images: list[ImageAssessment] = Field(default_factory=list)
    hero_index: int = Field(default=0, description="Índice da melhor imagem para capa")


class Pricing(BaseModel):
    cost_usd: float | None = None
    cost_basis: str = "max"
    cost_eur: float | None = None
    shipping_eur: float = 0.0
    sale_price_eur: float | None = None
    currency: str = "EUR"
    negotiable: bool = False


class PublishStatus(str, Enum):
    pending = "pending"
    dry_run = "dry_run"
    published = "published"
    failed = "failed"
    skipped = "skipped"


class PublishResult(BaseModel):
    channel: str
    status: PublishStatus = PublishStatus.pending
    external_id: str | None = None
    url: str | None = None
    message: str = ""
    payload: dict[str, Any] | None = None
    published_at: datetime | None = None


class StepTiming(BaseModel):
    step: str
    seconds: float
    ok: bool = True
    note: str = ""


class Product(BaseModel):
    """Registo completo de um produto ao longo do fluxo (data/products/<slug>/product.json)."""

    slug: str
    source: SourceProduct
    listing: ListingCopy | None = None
    pricing: Pricing = Field(default_factory=Pricing)
    landing_path: str | None = None
    landing_url: str | None = None
    public_image_urls: list[str] = Field(default_factory=list)
    publications: dict[str, PublishResult] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    overrides: dict[str, Any] = Field(default_factory=dict)
    timings: list[StepTiming] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def usable_images(self) -> list[ProductImage]:
        """Imagens aprovadas na triagem (ou todas, se não houve triagem), com ficheiro original."""
        return [i for i in self.source.images if not i.rejected and i.raw_path]

    @property
    def best_images(self) -> list[ProductImage]:
        imgs = [i for i in self.usable_images if i.enhanced_path]
        return sorted(imgs, key=lambda i: -(i.score or 0))

    @property
    def display_title(self) -> str:
        return self.listing.title if self.listing else self.source.title
