from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import Product, PublishResult, PublishStatus, utcnow


class PublishError(RuntimeError):
    pass


class BasePublisher(ABC):
    channel: str = "base"

    @abstractmethod
    def build_payload(self, product: Product) -> dict[str, Any]: ...

    @abstractmethod
    def _send(self, product: Product, payload: dict[str, Any]) -> PublishResult: ...

    @property
    def configured(self) -> bool:
        return True

    def publish(self, product: Product, dry_run: bool = False) -> PublishResult:
        """Constrói o payload e publica. Em `dry_run` (ou sem credenciais) só grava o payload."""
        payload = self.build_payload(product)
        if dry_run or not self.configured:
            reason = "dry-run" if dry_run else "sem credenciais configuradas"
            result = PublishResult(
                channel=self.channel,
                status=PublishStatus.dry_run,
                message=f"Payload gerado ({reason}); nada foi enviado.",
                payload=payload,
            )
        else:
            try:
                result = self._send(product, payload)
                result.published_at = utcnow()
            except PublishError as e:
                result = PublishResult(
                    channel=self.channel, status=PublishStatus.failed, message=str(e), payload=payload
                )
        product.publications[self.channel] = result
        return result
