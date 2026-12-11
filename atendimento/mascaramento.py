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

# 123.456.789-09 ou 12345678909. Os lookarounds impedem casar no meio de um
# número maior.
_CPF = re.compile(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?(\d{2})(?!\d)")

_EMAIL = re.compile(r"([A-Za-z0-9_])[A-Za-z0-9_.+-]*@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")

# +55 (11) 91234-5678, (11) 3456-7890, 11912345678, 11 91234 5678...
_TELEFONE = re.compile(r"(?<!\d)(?:\+?55[\s-]?)?\(?\d{2}\)?[\s-]?9?\d{4}[\s-]?(\d{4})(?!\d)")


def mascarar_texto(texto: str) -> str:
    # A ordem importa: 11 dígitos soltos viram CPF antes de o padrão de telefone
    # ter a chance de casar.
    texto = _CPF.sub(r"***.***.***-\1", texto)
    texto = _EMAIL.sub(r"\1***@\2", texto)
    return _TELEFONE.sub(r"(**) *****-\1", texto)


def mascarar(valor: Any) -> Any:
    """Mascara todos os textos de uma estrutura (dict, lista, tupla), sem alterá-la."""
    if isinstance(valor, str):
        return mascarar_texto(valor)
    if isinstance(valor, dict):
        return {chave: mascarar(item) for chave, item in valor.items()}
    if isinstance(valor, list | tuple):
        return type(valor)(mascarar(item) for item in valor)
    return valor
