"""
Leitura e escrita de credenciais dos sites de fornecedores.

Decisão Q8 (2026-05-15):
- Arquivo único `data/credenciais.json`, gitignored.
- Estrutura: { "almeida": { "email": "...", "senha": "..." }, "dantas": { ... } }
- A UI Streamlit ("Configurações") é o único ponto que escreve neste arquivo.
- O scraper só lê.

Segurança: senha fica em texto puro no disco do cliente. É equivalente a
um cookie de navegador salvo — mesma confiança. Máquina local, single-user
(ou dupla — os 2 operadores compartilham, Resp 3+12).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, TypedDict

from . import config


CAMINHO = config.DATA_DIR / "credenciais.json"


class Credencial(TypedDict):
    email: str
    senha: str


def carregar(fornecedor: str) -> Optional[Credencial]:
    """
    Retorna `{email, senha}` se houver credencial salva para o fornecedor.
    Retorna None se o arquivo não existe ou não tem entrada para esse nome.
    """
    if not CAMINHO.exists():
        return None
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        # Arquivo corrompido: JSON inválido OU bytes não-UTF-8 (cliente editou/
        # salvou em outra codificação — visto no Windows) → trata como sem
        # credencial em vez de derrubar o app.
        return None
    cred = dados.get(fornecedor)
    if not cred or not cred.get("email") or not cred.get("senha"):
        return None
    return {"email": cred["email"], "senha": cred["senha"]}


def salvar(fornecedor: str, email: str, senha: str) -> None:
    """
    Persiste credencial. Cria o arquivo se não existir. Sobrescreve a
    entrada do fornecedor se já existir; preserva outras entradas.
    """
    if CAMINHO.exists():
        try:
            dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                dados = {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            dados = {}
    else:
        dados = {}

    dados[fornecedor] = {"email": email, "senha": senha}
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def remover(fornecedor: str) -> None:
    """Apaga a credencial de um fornecedor. Útil em testes e troca de conta."""
    if not CAMINHO.exists():
        return
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return
    dados.pop(fornecedor, None)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


# === Chaves de API (Gemini, futuros provedores) ===
# Formato no mesmo arquivo: { "gemini": { "api_key": "..." }, ... }
# Estrutura distinta de email/senha para evitar confusão semântica;
# pequeno preço para clareza de intenção em vez de reciclar Credencial.


def carregar_chave_api(provider: str) -> Optional[str]:
    """Retorna a string da chave API de um provedor, ou None se não houver."""
    if not CAMINHO.exists():
        return None
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    cred = dados.get(provider)
    if not cred:
        return None
    chave = cred.get("api_key")
    return chave if chave else None


# === Condição de pagamento por fornecedor (Forma + Prazo) ===
# O preço nos sites varia conforme a condição de pagamento. Guardamos a escolha
# do operador (value para o scraper selecionar + texto para exibir) por fornecedor,
# numa seção própria do mesmo arquivo. Estrutura:
#   { "preferencias_pagamento": { "almeida": {forma_value, forma_texto,
#                                              prazo_value, prazo_texto}, ... } }
_CHAVE_PREF = "preferencias_pagamento"


def carregar_preferencia_pagamento(fornecedor: str) -> Optional[dict]:
    """Retorna `{forma_value, forma_texto, prazo_value, prazo_texto}` da condição
    de pagamento configurada para o fornecedor, ou None se não houver.

    O PRAZO é OPCIONAL: PIX e pagamento antecipado NÃO têm prazo no site (o modal
    só mostra a Forma) — exigir prazo forçava um valor falso, ex.: 'PIX · A VISTA
    (MÍNIMO R$ 300,00)' (achado 2026-07-09). Basta a FORMA para a condição valer."""
    if not CAMINHO.exists():
        return None
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    pref = (dados.get(_CHAVE_PREF) or {}).get(fornecedor)
    if not pref or not pref.get("forma_value"):
        return None
    return pref


def salvar_preferencia_pagamento(
    fornecedor: str, forma_value: str, forma_texto: str,
    prazo_value: str = "", prazo_texto: str = "",
) -> None:
    """Persiste a condição de pagamento escolhida. Preserva as outras entradas
    (credenciais, chaves de API, o outro fornecedor)."""
    if CAMINHO.exists():
        try:
            dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                dados = {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            dados = {}
    else:
        dados = {}

    dados.setdefault(_CHAVE_PREF, {})[fornecedor] = {
        "forma_value": forma_value, "forma_texto": forma_texto,
        "prazo_value": prazo_value, "prazo_texto": prazo_texto,
    }
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def carregar_pasta_backup() -> Optional[str]:
    """Pasta EXTERNA de backup (tipicamente uma pasta do Google Drive na máquina
    do cliente) — o off-site que protege contra pane do disco C:. None se não
    configurada."""
    if not CAMINHO.exists():
        return None
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    if not isinstance(dados, dict):
        return None
    caminho = (dados.get("pasta_backup") or "").strip()
    return caminho or None


def salvar_pasta_backup(caminho: str) -> None:
    """Persiste a pasta externa de backup (preserva as outras entradas)."""
    if CAMINHO.exists():
        try:
            dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                dados = {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            dados = {}
    else:
        dados = {}
    dados["pasta_backup"] = (caminho or "").strip()
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


RITMOS_BUSCA = ("seguro", "rapido")


def carregar_ritmo_busca() -> Optional[str]:
    """Ritmo da busca em lote escolhido em Configurações → Sistema ('seguro'
    ou 'rapido' — ver config.SCRAPER_RITMO_PADRAO). None se nunca foi
    escolhido: vale o padrão de fábrica."""
    if not CAMINHO.exists():
        return None
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    if not isinstance(dados, dict):
        return None
    ritmo = dados.get("ritmo_busca")
    return ritmo if ritmo in RITMOS_BUSCA else None


def salvar_ritmo_busca(ritmo: str) -> None:
    """Persiste o ritmo da busca em lote (preserva as outras entradas)."""
    if ritmo not in RITMOS_BUSCA:
        raise ValueError(f"ritmo de busca inválido: {ritmo!r}")
    if CAMINHO.exists():
        try:
            dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                dados = {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            dados = {}
    else:
        dados = {}
    dados["ritmo_busca"] = ritmo
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def carregar_margem_venda() -> Optional[str]:
    """Coluna do cenário de margem escolhido para pré-preencher o PREÇO VENDA
    ('Z'=15%, 'AA'=12%, 'AB'=7%). None se não configurada — o app usa o padrão
    de fábrica (config.MARGEM_VENDA_PADRAO)."""
    if not CAMINHO.exists():
        return None
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    if not isinstance(dados, dict):
        return None
    col = (dados.get("margem_venda") or "").strip()
    return col or None


def salvar_margem_venda(coluna: str) -> None:
    """Persiste a coluna do cenário de margem escolhido (preserva as outras
    entradas). Vira o 'padrão' do cliente para os próximos pregões."""
    if CAMINHO.exists():
        try:
            dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                dados = {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            dados = {}
    else:
        dados = {}
    dados["margem_venda"] = (coluna or "").strip()
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def salvar_chave_api(provider: str, api_key: str) -> None:
    """Persiste uma chave API. Cria o arquivo se não existir, sobrescreve a
    entrada do provider, preserva outras entradas."""
    if CAMINHO.exists():
        try:
            dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                dados = {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            dados = {}
    else:
        dados = {}

    dados[provider] = {"api_key": api_key}
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


# === API de Integração dos fornecedores (Agile B2B — Q23) ===
# Com a API configurada, a busca daquele fornecedor sai do site (login com
# reCAPTCHA, Q22) e passa a usar a cópia do catálogo feita pela API. Estrutura:
#   { "api_fornecedores": { "almeida": {client_id, client_secret,
#                                       tabela_preco, desconto_pct} } }
# `tabela_preco`: id da tabela do cliente na API (a 1, "PB->PB", para a Almeida);
# `desconto_pct`: o quanto o preço do cliente fica abaixo da tabela (desconto de
# funcionário + condição de pagamento — 20% na Almeida, confirmado 2026-11-30).
_CHAVE_API = "api_fornecedores"


def _ler_tudo() -> dict:
    if not CAMINHO.exists():
        return {}
    try:
        dados = json.loads(CAMINHO.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _gravar_tudo(dados: dict) -> None:
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    CAMINHO.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def carregar_api(fornecedor: str) -> Optional[dict]:
    """`{client_id, client_secret, tabela_preco, desconto_pct}` ou None."""
    cred = (_ler_tudo().get(_CHAVE_API) or {}).get(fornecedor)
    if not isinstance(cred, dict) or not cred.get("client_id") or not cred.get("client_secret"):
        return None
    try:
        desconto = float(cred.get("desconto_pct") or 0)
    except (TypeError, ValueError):
        desconto = 0.0
    return {"client_id": str(cred["client_id"]), "client_secret": str(cred["client_secret"]),
            "tabela_preco": str(cred.get("tabela_preco") or "1"), "desconto_pct": desconto}


def salvar_api(fornecedor: str, client_id: str, client_secret: str,
               tabela_preco: str, desconto_pct: float) -> None:
    if not (0 <= float(desconto_pct) < 100):
        raise ValueError("desconto fora de 0–99%")
    dados = _ler_tudo()
    dados.setdefault(_CHAVE_API, {})[fornecedor] = {
        "client_id": client_id, "client_secret": client_secret,
        "tabela_preco": str(tabela_preco), "desconto_pct": float(desconto_pct)}
    _gravar_tudo(dados)


def remover_api(fornecedor: str) -> None:
    """Desliga a API do fornecedor — a busca volta a usar o site."""
    dados = _ler_tudo()
    if fornecedor in (dados.get(_CHAVE_API) or {}):
        del dados[_CHAVE_API][fornecedor]
        _gravar_tudo(dados)


def fornecedor_configurado(fornecedor: str) -> bool:
    """Há como buscar neste fornecedor: pela API ou pelo site."""
    return carregar_api(fornecedor) is not None or carregar(fornecedor) is not None
