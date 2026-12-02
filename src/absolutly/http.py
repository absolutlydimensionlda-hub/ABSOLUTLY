"""Utilitários HTTP partilhados: cliente com retries exponenciais para 429/5xx e erros de rede."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}


def request_with_retry(
    client: httpx.Client, method: str, url: str, retries: int = 3, backoff: float = 1.0, **kw: Any
) -> httpx.Response:
    """Executa o pedido; repete em 429/5xx/erro de rede com espera exponencial (1s, 2s, 4s)."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = client.request(method, url, **kw)
            if r.status_code not in RETRY_STATUS or attempt == retries:
                return r
            wait = float(r.headers.get("Retry-After") or backoff * (2**attempt))
            log.warning("%s %s -> %s; nova tentativa em %.0fs", method, url, r.status_code, wait)
        except httpx.HTTPError as e:
            last_exc = e
            if attempt == retries:
                raise
            wait = backoff * (2**attempt)
            log.warning("%s %s falhou (%s); nova tentativa em %.0fs", method, url, e, wait)
        time.sleep(wait)
    raise last_exc or RuntimeError("request_with_retry: estado inesperado")
