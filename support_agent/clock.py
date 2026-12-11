"""A data de hoje no fuso do negócio.

Prazo de entrega e janela de reembolso são contados em dias de calendário de
Brasília, não no fuso do servidor (no Cloud Run, UTC).
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("America/Sao_Paulo")


def today() -> date:
    return datetime.now(TIMEZONE).date()
