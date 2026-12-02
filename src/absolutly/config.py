"""Configuração central (variáveis de ambiente / .env)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OLXSettings(BaseSettings):
    """Credenciais e defaults da OLX Portugal (Partner API v2)."""

    model_config = SettingsConfigDict(env_prefix="OLX_", env_file=".env", extra="ignore")

    base_url: str = "https://www.olx.pt/api/"
    client_id: str = ""
    client_secret: str = ""
    refresh_token: str = ""
    city_id: int | None = None
    district_id: int | None = None
    advertiser_type: str = "business"  # private | business
    default_category_id: int | None = None
    auto_activate: bool = True
    token_cache: Path = Path(".olx_token.json")

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.city_id)


class VSNSettings(BaseSettings):
    """Publicador genérico para o site de venda VSN (REST JSON)."""

    model_config = SettingsConfigDict(env_prefix="VSN_", env_file=".env", extra="ignore")

    api_url: str = ""
    api_token: str = ""
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    timeout: float = 30.0

    @property
    def configured(self) -> bool:
        return bool(self.api_url)


class Settings(BaseSettings):
    """Definições gerais do fluxo."""

    model_config = SettingsConfigDict(env_prefix="ABSOLUTLY_", env_file=".env", extra="ignore")

    data_dir: Path = Path("data")
    site_dir: Path = Path("docs")
    site_base_url: str = "https://absolutlydimensionlda-hub.github.io/ABSOLUTLY"

    brand_name: str = "Absolutly Dimension"
    contact_name: str = "Absolutly Dimension"
    contact_phone: str = ""
    contact_email: str = ""
    whatsapp: str = ""  # número internacional sem '+', ex.: 351912345678

    claude_model: str = "claude-opus-5"
    claude_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    claude_max_tokens: int = 16000
    ai_image_max_px: int = 768  # as imagens enviadas ao Claude são reduzidas a este lado maior (custo)

    # Preço: Alibaba (USD) -> preço de venda em EUR
    cost_basis: Literal["max", "min", "avg"] = (
        "max"  # "max" = preço do escalão mais pequeno (compras de poucas unidades)
    )
    usd_eur_rate: float = 0.92
    shipping_eur: float = 6.0
    margin_multiplier: float = 2.2
    fees_rate: float = 0.03
    vat_rate: float = 0.23
    round_to_99: bool = True

    # Imagens
    image_size: int = 1200
    max_images: int = 8
    use_rembg: bool = True
    watermark_text: str = ""
    workers: int = 4

    # Scraper
    headless: bool = True
    chromium_path: str = ""  # opcional: executável do Chromium (ex.: /opt/pw-browsers/chromium)
    scrape_timeout_ms: int = 60_000
    scrape_retries: int = 2
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )

    olx: OLXSettings = Field(default_factory=OLXSettings)
    vsn: VSNSettings = Field(default_factory=VSNSettings)


def get_settings() -> Settings:
    return Settings()
