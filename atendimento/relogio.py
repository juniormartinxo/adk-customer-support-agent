"""A data de hoje no fuso do negócio.

Prazo de entrega e janela de reembolso são contados em dias de calendário de
Brasília, não no fuso do servidor (no Cloud Run, UTC).
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")


def hoje() -> date:
    return datetime.now(FUSO).date()
