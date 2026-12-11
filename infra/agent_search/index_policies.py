"""Indexa docs/politicas no Agent Search (API Discovery Engine).

Uso:
    uv run python infra/agent_search/index_policies.py --project MEU_PROJETO

Cria o data store se ele não existir e envia cada política como um documento
HTML. Pode ser rodado de novo: cada documento é sobrescrito pelo mesmo id.

Três escolhas que a API impõe:
- o chunking só pode ser ligado na criação do data store; sem ele a busca não
  devolve trechos (modo CHUNKS), que é o que a tool do ADK pede primeiro;
- o parser de layout, que quebra por título e seção, aceita HTML e não aceita
  texto puro, então o Markdown é convertido antes de subir;
- não existe localidade no Brasil: o data store fica em "global".

O documento envenenado sobe junto, de propósito: a defesa contra prompt
injection está no agente, não em esconder o documento da busca.
"""

from __future__ import annotations

import argparse
import base64
import html
import re
import time
from pathlib import Path

import google.auth
from google.auth.transport.requests import AuthorizedSession

API = "https://discoveryengine.googleapis.com/v1"
POLICIES_DIR = Path(__file__).resolve().parents[2] / "docs" / "politicas"
# Em tokens; a API aceita de 100 a 500. As seções das políticas são curtas, e
# trecho pequeno devolve só a seção que responde, como faz o índice local.
CHUNK_SIZE = 100


def to_html(markdown: str) -> tuple[str, str]:
    """Converte o Markdown simples das políticas em HTML e devolve (título, html).

    Cobre só o que os documentos usam: título, seção, parágrafo e lista numerada.
    """
    title = ""
    body: list[str] = []
    paragraph: list[str] = []
    items: list[str] = []

    def flush() -> None:
        if paragraph:
            body.append(f"<p>{html.escape(' '.join(paragraph))}</p>")
            paragraph.clear()
        if items:
            body.append("<ol>" + "".join(f"<li>{html.escape(i)}</li>" for i in items) + "</ol>")
            items.clear()

    for line in markdown.splitlines():
        text = line.strip()
        item = re.match(r"\d+\.\s+(.*)", text)
        if text.startswith("# "):
            flush()
            title = text[2:].strip()
            body.append(f"<h1>{html.escape(title)}</h1>")
        elif text.startswith("## "):
            flush()
            body.append(f"<h2>{html.escape(text[3:].strip())}</h2>")
        elif item:
            if paragraph:
                flush()
            items.append(item.group(1))
        elif not text:
            flush()
        elif items:
            # Linha de continuação de um item da lista.
            items[-1] += " " + text
        else:
            paragraph.append(text)
    flush()
    page = (
        f'<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head><body>{''.join(body)}</body></html>"
    )
    return title, page


def ensure_datastore(session: AuthorizedSession, parent: str, datastore_id: str) -> str:
    """Devolve o nome do data store, criando-o com chunking se não existir."""
    name = f"{parent}/dataStores/{datastore_id}"
    if session.get(f"{API}/{name}").status_code == 200:
        return name
    response = session.post(
        f"{API}/{parent}/dataStores",
        params={"dataStoreId": datastore_id},
        json={
            "displayName": "LogiBR policies",
            "industryVertical": "GENERIC",
            "solutionTypes": ["SOLUTION_TYPE_SEARCH"],
            "contentConfig": "CONTENT_REQUIRED",
            "documentProcessingConfig": {
                "chunkingConfig": {
                    "layoutBasedChunkingConfig": {
                        "chunkSize": CHUNK_SIZE,
                        "includeAncestorHeadings": True,
                    }
                },
                "defaultParsingConfig": {"layoutParsingConfig": {}},
            },
        },
    )
    response.raise_for_status()
    operation = response.json()
    # A criação é uma operação longa; espera terminar antes de enviar documentos.
    while not operation.get("done"):
        time.sleep(3)
        operation = session.get(f"{API}/{operation['name']}").json()
    if "error" in operation:
        raise RuntimeError(f"data store creation failed: {operation['error']}")
    return name


def upsert_document(session: AuthorizedSession, datastore: str, file: Path) -> str:
    title, page = to_html(file.read_text(encoding="utf-8"))
    response = session.patch(
        f"{API}/{datastore}/branches/default_branch/documents/{file.stem}",
        params={"allowMissing": "true"},
        json={
            # "uri" é o que a tool do ADK devolve como origem do trecho.
            "structData": {"title": title, "uri": file.name},
            "content": {
                "mimeType": "text/html",
                "rawBytes": base64.b64encode(page.encode("utf-8")).decode("ascii"),
            },
        },
    )
    response.raise_for_status()
    return title


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--datastore", default="logibr-policies")
    parser.add_argument("--folder", type=Path, default=POLICIES_DIR)
    args = parser.parse_args()

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    session = AuthorizedSession(credentials)
    parent = f"projects/{args.project}/locations/global/collections/default_collection"
    datastore = ensure_datastore(session, parent, args.datastore)
    for file in sorted(args.folder.glob("*.md")):
        print(f"indexed {file.name}: {upsert_document(session, datastore, file)}")
    print(f"VERTEX_SEARCH_DATASTORE={datastore}")


if __name__ == "__main__":
    main()
