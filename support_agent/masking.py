"""Mascaramento de CPF, e-mail e telefone.

É aplicado em dois pontos: antes de logar e antes de qualquer texto ir ao modelo.
A máscara é parcial (sobram os 2 últimos dígitos do CPF, os 4 últimos do telefone
e a primeira letra do e-mail) para o cliente reconhecer o próprio dado. Isso reduz
a exposição, mas não é anonimização.

Na dúvida, mascara: uma sequência solta de 10 ou 11 dígitos é tratada como
telefone ou CPF mesmo que seja outra coisa. Falso positivo custa um número
ilegível no log; falso negativo custa um dado pessoal vazado.
"""

from __future__ import annotations

import re
from typing import Any

# 123.456.789-09, 12345678909 ou 123 456 789 09 (um espaço no lugar de ponto ou
# hífen). Os lookarounds impedem casar no meio de um número maior.
_CPF = re.compile(r"(?<!\d)\d{3}[. ]?\d{3}[. ]?\d{3}[- ]?(\d{2})(?!\d)")

_EMAIL = re.compile(r"([A-Za-z0-9_])[A-Za-z0-9_.+-]*@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")

# +55 (11) 91234-5678, (11) 3456-7890, 11912345678, 11 91234 5678, 11 9 1234 5678...
_PHONE = re.compile(r"(?<!\d)(?:\+?55[\s-]?)?\(?\d{2}\)?[\s-]?(?:9[\s-]?)?\d{4}[\s-]?(\d{4})(?!\d)")


def mask_text(text: str) -> str:
    # A ordem importa: 11 dígitos soltos viram CPF antes de o padrão de telefone
    # ter a chance de casar.
    text = _CPF.sub(r"***.***.***-\1", text)
    text = _EMAIL.sub(r"\1***@\2", text)
    return _PHONE.sub(r"(**) *****-\1", text)


def mask(value: Any) -> Any:
    """Mascara todos os textos de uma estrutura (dict, lista, tupla), sem alterá-la."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {key: mask(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(mask(item) for item in value)
    return value
