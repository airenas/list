"""Client for the number-normalization service."""

from __future__ import annotations

import httpx
from common.logging_config import LoggerMixin
from pydantic import BaseModel, ConfigDict, Field


class NormalizationSpan(BaseModel):
    model_config = ConfigDict(strict=True)

    start: int = Field(alias="from", ge=0)
    end: int = Field(alias="to", ge=0)
    text: str


class NormalizationResult(BaseModel):
    model_config = ConfigDict(strict=True)

    result: str
    spans: list[NormalizationSpan]


class NumberNormalizer(LoggerMixin):
    def __init__(self, url: str | None):
        if not url:
            raise ValueError("WORKER_INVNORM_URL must be configured")
        parsed = httpx.URL(url)
        if parsed.scheme not in ("http", "https") or not parsed.host:
            raise ValueError("WORKER_INVNORM_URL must be an HTTP(S) URL")
        self.logger.info("init", url=url)
        self.url = url

    async def normalize(
        self, client: httpx.AsyncClient, texts: list[str]
    ) -> list[NormalizationResult]:
        input_data = [{"text": text} for text in texts]
        self.logger.info("call")
        response = await client.post(self.url, params={"full": "1"}, json=input_data)
        response.raise_for_status()
        resp_data = response.json()
        if not isinstance(resp_data, list):
            raise ValueError("Invalid response from number normalization service")

        res = []
        for texts in resp_data:
            if not isinstance(texts, dict):
                raise ValueError("Invalid response from number normalization service")
            res.append(NormalizationResult.model_validate(texts))
        self.logger.info("ok")
        return res
