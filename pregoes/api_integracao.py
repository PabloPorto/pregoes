"""API de Integração da Agile B2B — catálogo e preços dos fornecedores (Q23).

Almeida e Dantas rodam na mesma plataforma de loja (Agile B2B), que oferece
uma API oficial para sistemas externos. Desde 17/11/2026 o login do robô no
site é recusado pelo reCAPTCHA (Q22); a API é o caminho liberado pelos
próprios fornecedores, com credencial e permissões criadas por eles.

Decisões:

- **Cópia local em vez de consulta item a item.** A API não tem busca por
  relevância (só listagem com filtros). Copiar o catálogo inteiro custa ~250
  requisições (30 mil produtos, 250 por página) e deixa a busca local
  instantânea, sem limite de consultas do site e sem login com reCAPTCHA.
  A cópia vale `config.API_COPIA_VALIDADE_HORAS`; a busca em lote renova
  quando venceu (`garantir_copia`).
- **A busca segue o formato da do site.** `FornecedorAPI` tem os métodos das
  classes do scraper; as consultas são as mesmas (`_montar_camadas`), o corte
  é o da `relevancia()` de sempre. O que muda é a fonte dos candidatos (a
  cópia) e a ORDEM: `ranking.nota` (relevância × medidas do pedido ×
  substantivo), medida contra 600 escolhas reais dos operadores.
- **Preço = tabela do cliente × (1 − desconto).** Na Almeida, a tabela 1
  ("01 - PARAIBA (PB->PB)") a 80% bateu centavo a centavo com o preço do site
  em 31 de 40 produtos (2026-11-30); o responsável confirmou que o cliente é
  da PB e tem desconto de funcionário + condição de pagamento. Promoções do
  site NÃO vêm pela API (2 dos 40 estavam a 60%): o preço da API pode ficar
  ACIMA do site nesses casos — erra para mais, o lado seguro da proposta.
- **Identificação honesta.** A Cloudflare deles barra o User-Agent padrão do
  Python (erro 1010); mandamos `Pregoes-Integracao/<versão>` — o nome do
  sistema, sem fingir ser navegador.
- **Só leitura.** Nenhuma chamada de escrita. Credenciais e token nunca vão
  para o log.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Optional

from rapidfuzz import fuzz

from . import config, credenciais, db, ranking
from .normalizador import normalizar_descricao

_log = logging.getLogger(__name__)

BASE_URL = "https://api-integracao.agileecommerce.com.br/api"
_POR_PAGINA = 250            # máximo aceito pela API
_PAUSA_ENTRE_PAGINAS_S = 0.3  # o limite de taxa não é publicado: sem rajada
_TENTATIVAS_429 = 5
_TIMEOUT_S = 60

# Site de cada fornecedor — só para montar o link "ver no site" do produto.
_SITES = {"almeida": "https://www.almeidadistribuidor.com.br",
          "dantas": "https://www.dantasdistribuidora.com.br"}

# Candidatos que a cópia entrega por consulta, ANTES do filtro de relevância
# (o site entregava ~24). Mais folga aqui custa pouco e dá ao ranking de
# relevância mais de onde escolher.
_CANDIDATOS_POR_CONSULTA = 60


class ErroAPI(RuntimeError):
    """Falha ao falar com a API (rede, credencial, permissão)."""


def _user_agent() -> str:
    return f"Pregoes-Integracao/{config.VERSAO_APP}"


# --------------------------------------------------------------------------
# Cliente HTTP (só leitura)
# --------------------------------------------------------------------------

class _Cliente:
    def __init__(self, client_id: str, client_secret: str):
        self._id = client_id
        self._segredo = client_secret
        self._token: Optional[str] = None

    def _pedir(self, metodo: str, caminho: str, corpo: Optional[dict] = None,
               autenticado: bool = True) -> dict:
        cab = {"Accept": "application/json", "User-Agent": _user_agent()}
        dados = None
        if corpo is not None:
            dados = json.dumps(corpo).encode("utf-8")
            cab["Content-Type"] = "application/json"
        if autenticado:
            cab["Authorization"] = f"Bearer {self._token}"
        req = urllib.request.Request(f"{BASE_URL}/{caminho}", data=dados, headers=cab,
                                     method=metodo)
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8"))

    def entrar(self) -> None:
        try:
            resp = self._pedir("POST", "usuario/login",
                               {"client_id": self._id, "client_secret": self._segredo},
                               autenticado=False)
        except urllib.error.HTTPError as e:
            raise ErroAPI(f"a API recusou o login (HTTP {e.code}) — confira o client_id "
                          "e o client_secret") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ErroAPI(f"sem resposta da API ({type(e).__name__})") from None
        self._token = resp.get("Token")
        if not self._token:
            raise ErroAPI("a API respondeu ao login sem token")

    def get(self, recurso: str, **params) -> dict:
        """GET em /integracao/<recurso>. 401 → entra de novo (token vencido),
        uma vez; 429 → espera progressiva; o resto vira ErroAPI."""
        if self._token is None:
            self.entrar()
        caminho = f"integracao/{recurso}"
        if params:
            caminho += "?" + urllib.parse.urlencode(params)
        reentrou = False
        for tentativa in range(_TENTATIVAS_429 + 1):
            try:
                resp = self._pedir("GET", caminho)
            except urllib.error.HTTPError as e:
                if e.code == 401 and not reentrou:
                    reentrou = True
                    self.entrar()
                    continue
                if e.code == 429 and tentativa < _TENTATIVAS_429:
                    time.sleep(5 * (tentativa + 1))
                    continue
                if e.code in (401, 403):
                    raise ErroAPI(f"sem permissão para ler '{recurso}' (HTTP {e.code}) — "
                                  "peça ao fornecedor para liberar a leitura") from None
                raise ErroAPI(f"a API falhou ao ler '{recurso}' (HTTP {e.code})") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise ErroAPI(f"sem resposta da API ao ler '{recurso}' "
                              f"({type(e).__name__})") from None
            if isinstance(resp, dict) and resp.get("error"):
                raise ErroAPI(f"a API recusou a consulta de '{recurso}': "
                              f"{resp['error'].get('message', '')}")
            return resp
        raise ErroAPI(f"a API limitou as consultas de '{recurso}' (HTTP 429)")

    def todas_as_paginas(self, recurso: str, **params) -> Iterator[dict]:
        pagina = 1
        while True:
            resp = self.get(recurso, page=pagina, limit=_POR_PAGINA, **params)
            yield from resp.get("data") or []
            paginas = int((resp.get("meta") or {}).get("pages") or 1)
            if pagina >= paginas:
                return
            pagina += 1
            time.sleep(_PAUSA_ENTRE_PAGINAS_S)


def _cliente(fornecedor: str) -> tuple[_Cliente, dict]:
    cred = credenciais.carregar_api(fornecedor)
    if cred is None:
        raise ErroAPI(f"API da {fornecedor.capitalize()} não configurada")
    return _Cliente(cred["client_id"], cred["client_secret"]), cred


def _tabela_nao_achada(cli: _Cliente, numero: str) -> Optional[str]:
    """Quem cola as chaves de uma loja nova não sabe o número da tabela: em vez
    de um erro seco, a recusa lista as tabelas que a loja tem. None se a lista
    não dá para ler."""
    try:
        tabelas = [t for t in cli.todas_as_paginas("tabelas_preco") if t.get("ativo", True)]
    except ErroAPI:
        return None
    if not tabelas:
        return None
    tabelas.sort(key=lambda t: (len(str(t.get("id"))), str(t.get("id"))))
    lista = "; ".join(f"{t.get('id')} = {t.get('nome')}" for t in tabelas)
    return f"a tabela de preço {numero} não existe nesta loja. As tabelas dela são: {lista}"


def testar(fornecedor: str) -> dict:
    """Login + uma leitura pequena — para a tela de Configurações."""
    cli, cred = _cliente(fornecedor)
    cli.entrar()
    tabela = cli.get(f"tabelas_preco/{cred['tabela_preco']}")
    dados = tabela.get("data") if isinstance(tabela, dict) else None
    if not isinstance(dados, dict) or not dados:
        # A API real responde 200 com "data" vazio para tabela que não existe.
        raise ErroAPI(_tabela_nao_achada(cli, cred["tabela_preco"])
                      or f"a tabela de preço {cred['tabela_preco']} não existe nesta loja")
    nome = dados.get("nome")
    produtos = cli.get("produtos", limit=1, fields="id")
    total = int((produtos.get("meta") or {}).get("total") or 0)
    return {"tabela_nome": nome, "total_produtos": total}


# --------------------------------------------------------------------------
# Cópia do catálogo
# --------------------------------------------------------------------------

_trava_copia = threading.Lock()


def _agora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def ultima_copia(fornecedor: str) -> Optional[dict]:
    """`{tabela_preco, n_produtos, concluida_em}` da última cópia, ou None."""
    try:
        conn = db.conectar()
    except Exception:
        return None
    try:
        row = conn.execute("SELECT tabela_preco, n_produtos, concluida_em FROM api_copias "
                           "WHERE fornecedor = ?", (fornecedor,)).fetchone()
    except Exception:          # banco antigo, sem a tabela
        row = None
    finally:
        conn.close()
    return dict(row) if row else None


def copia_vencida(fornecedor: str) -> bool:
    copia = ultima_copia(fornecedor)
    cred = credenciais.carregar_api(fornecedor)
    if copia is None or cred is None or copia["tabela_preco"] != cred["tabela_preco"]:
        return True
    feita = datetime.strptime(copia["concluida_em"], "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - feita > timedelta(hours=config.API_COPIA_VALIDADE_HORAS)


def sincronizar(fornecedor: str,
                progresso: Optional[Callable[[str], None]] = None) -> int:
    """Copia produtos ativos com preço na tabela do cliente para `api_catalogo`
    (substitui a cópia anterior numa transação só: se falhar no meio, a cópia
    antiga continua valendo). Devolve quantos produtos ficaram."""
    with _trava_copia:
        return _sincronizar(fornecedor, progresso or (lambda _m: None))


def _sincronizar(fornecedor: str, avisar: Callable[[str], None]) -> int:
    inicio = time.monotonic()
    cli, cred = _cliente(fornecedor)
    tabela = cred["tabela_preco"]
    nome = fornecedor.capitalize()

    avisar(f"Copiando marcas da {nome}…")
    marcas = {str(m["id"]): (m.get("nome") or "").strip()
              for m in cli.todas_as_paginas("marcas", fields="id,nome")}

    avisar(f"Copiando os preços da {nome}…")
    precos: dict[str, float] = {}
    for p in cli.todas_as_paginas("produtos_tabelas_preco", id_tabela_preco=tabela):
        if str(p.get("id_tabela_preco")) != tabela:   # filtro ignorado = não confio
            raise ErroAPI("a API não filtrou os preços pela tabela do cliente")
        preco = p.get("preco1")
        if p.get("ativo") and preco and float(preco) > 0:
            precos[str(p["id_produto"])] = float(preco)

    avisar(f"Copiando o catálogo da {nome}…")
    linhas = []
    for p in cli.todas_as_paginas("produtos", fields="id,codigo,nome,ncm,id_marca,unidade,ativo"):
        preco = precos.get(str(p.get("id")))
        if not p.get("ativo") or preco is None or not p.get("codigo") or not p.get("nome"):
            continue
        linhas.append((fornecedor, str(p["codigo"]).strip(), " ".join(str(p["nome"]).split()),
                       marcas.get(str(p.get("id_marca"))) or None,
                       re.sub(r"\D", "", str(p.get("ncm") or "")) or None,
                       (p.get("unidade") or None), preco))
    if not linhas:
        raise ErroAPI("a API não devolveu nenhum produto com preço na tabela "
                      f"{tabela} — confira a tabela de preço configurada")

    conn = db.conectar()
    try:
        with conn:
            conn.execute("DELETE FROM api_catalogo WHERE fornecedor = ?", (fornecedor,))
            conn.executemany("INSERT OR REPLACE INTO api_catalogo (fornecedor, codigo, nome, "
                             "marca, ncm, unidade, preco_tabela) VALUES (?,?,?,?,?,?,?)", linhas)
            conn.execute("INSERT OR REPLACE INTO api_copias (fornecedor, tabela_preco, "
                         "n_produtos, concluida_em) VALUES (?,?,?,?)",
                         (fornecedor, tabela, len(linhas), _agora()))
    finally:
        conn.close()
    _log.info("API %s: catálogo copiado — %d produtos com preço na tabela %s "
              "(%d marcas, %d preços) em %.0f s", fornecedor, len(linhas), tabela,
              len(marcas), len(precos), time.monotonic() - inicio)
    return len(linhas)


def garantir_copia(fornecedor: str, progresso: Optional[Callable[[str], None]] = None) -> None:
    """Renova a cópia se venceu. Falha ao renovar com uma cópia antiga em mãos
    não derruba a busca: segue com a antiga e registra no log."""
    if not copia_vencida(fornecedor):
        return
    try:
        sincronizar(fornecedor, progresso)
    except ErroAPI:
        if ultima_copia(fornecedor) is None:
            raise
        _log.warning("API %s: não consegui renovar a cópia do catálogo — sigo com a "
                     "anterior", fornecedor, exc_info=True)


# --------------------------------------------------------------------------
# Busca na cópia — mesmo formato das classes do scraper
# --------------------------------------------------------------------------

_RE_MEDIDA = re.compile(r"^(?:dn)?(\d+(?:[.,]\d+)?)(?:mm)?$")
_RE_X_COMPOSTO = re.compile(r"(?<=[\d\"'])x(?=\d)")


def _chave(token: str) -> str:
    """Forma comparável de uma palavra. O edital diz "25mm" e o cadastro diz
    "DN25" (e às vezes só "25"): as três viram a mesma chave de medida — a
    busca do site já tratava essa equivalência."""
    m = _RE_MEDIDA.match(token)
    return f"#{m.group(1).replace(',', '.')}" if m else token


def _chaves(texto_canon: str) -> set[str]:
    """Palavras de busca de um texto no vocabulário comum (`ranking.canon`).
    Medida composta é separada: "20x1/2" → #20 e 1/2; "3/16x3" → 3/16 e #3."""
    saida: set[str] = set()
    for tok in texto_canon.split():
        tok = tok.strip(".,;()\"'")
        if not tok or tok in ranking.PALAVRAS_VAZIAS:
            continue
        for parte in _RE_X_COMPOSTO.split(tok):
            parte = parte.strip(".,;()\"'")
            if parte:
                saida.add(_chave(parte))
    return saida


def _slug(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


class FornecedorAPI:
    """Fornecedor atendido pela cópia do catálogo (sem navegador, sem site).

    Mesmo formato das classes do scraper (`buscar`, `buscar_por_codigo`), para
    o lote, a Camada 0 e o aprendizado funcionarem sem mudança. As consultas
    são as do site (`scraper._montar_camadas`, parando na 1ª que traz produto
    relevante); os candidatos vêm da cópia, pelas palavras em comum pesadas
    pela raridade; a ordem e o corte são da `ranking.nota` (relevância ×
    medidas × substantivo) — ver a medição no topo daquela seção."""

    sem_navegador = True
    _http_cookie = None
    _page = None

    def __init__(self, nome: str):
        from . import scraper
        cred = credenciais.carregar_api(nome)
        if cred is None:
            raise ErroAPI(f"API da {nome.capitalize()} não configurada")
        self.nome = nome
        self._fator = 1 - cred["desconto_pct"] / 100
        self._scraper = scraper
        conn = db.conectar()
        try:
            rows = conn.execute("SELECT codigo, nome, marca, ncm, preco_tabela FROM "
                                "api_catalogo WHERE fornecedor = ?", (nome,)).fetchall()
        finally:
            conn.close()
        if not rows:
            raise ErroAPI(f"o catálogo da {nome.capitalize()} ainda não foi copiado da API")
        self._cred = cred
        self._copia_em = (ultima_copia(nome) or {}).get("concluida_em")
        self._produtos = [tuple(r) for r in rows]
        self._por_codigo = {r[0]: i for i, r in enumerate(self._produtos)}
        # Nomes no vocabulário comum a pedido e cadastro (DN25 = 25mm, tubo
        # para água fria = tubo soldável…).
        self._nomes = [ranking.canon(normalizar_descricao(r[1])) for r in self._produtos]
        # Índice palavra → produtos, para escolher candidatos como um buscador:
        # pelas palavras em comum, pesadas pela raridade (IDF).
        self._chaves_nome = [_chaves(n) for n in self._nomes]
        self._indice: dict[str, list[int]] = {}
        for i, chaves in enumerate(self._chaves_nome):
            for k in chaves:
                self._indice.setdefault(k, []).append(i)
        n = len(self._produtos)
        self._peso = {k: math.log(n / len(v)) for k, v in self._indice.items()}
        # Abreviações do edital ("sold", "esg", "trip") → palavras do cadastro
        # que começam assim.
        self._por_prefixo: dict[str, list[str]] = {}
        for k in self._indice:
            if k.isalpha() and len(k) >= 5:
                for tam in range(3, min(len(k), 7)):
                    self._por_prefixo.setdefault(k[:tam], []).append(k)
        self.carregada_em = time.monotonic()

    def atual(self, validade: bool) -> bool:
        """Esta instância ainda serve? Não, se a API foi desligada ou trocada
        (chaves, tabela, desconto), se houve cópia nova desde que carreguei, ou
        — com `validade` — se a cópia venceu."""
        if credenciais.carregar_api(self.nome) != self._cred:
            return False
        if (ultima_copia(self.nome) or {}).get("concluida_em") != self._copia_em:
            return False
        return not (validade and copia_vencida(self.nome))

    def _resultado(self, i: int, confianca: str):
        codigo, nome, marca, ncm, preco_tabela = self._produtos[i]
        base = _SITES.get(self.nome)
        return self._scraper.ResultadoBusca(
            descricao_encontrada=nome, marca=marca or "", preco=round(preco_tabela * self._fator, 2),
            codigo_fornecedor=codigo, confianca=confianca, fornecedor=self.nome,
            ncm=ncm, url=f"{base}/{_slug(nome)}-{codigo}-1" if base else None)

    # --- candidatos ----------------------------------------------------------
    def _pesos_do_pedido(self, alvo: str) -> dict[str, float]:
        pesos: dict[str, float] = {}
        for k in _chaves(alvo):
            if k in self._indice:
                pesos[k] = self._peso[k]
            elif k.isalpha() and 3 <= len(k) <= 6:
                expandidas = self._por_prefixo.get(k, [])
                if 0 < len(expandidas) <= 6:        # abreviação clara, não um prefixo qualquer
                    for e in expandidas:
                        pesos[e] = self._peso[e] * 0.8
        return pesos

    def _candidatos(self, alvo: str, menos_sobra: bool = False) -> list[int]:
        """Os produtos com mais palavras do pedido (no vocabulário comum) em
        comum, pesadas pela raridade; empate decidido pela semelhança do
        texto. O corte de relevância vem depois."""
        pesos = self._pesos_do_pedido(alvo)
        pontos: dict[int, float] = {}
        for k, w in pesos.items():
            for i in self._indice.get(k, ()):
                pontos[i] = pontos.get(i, 0.0) + w
        if not pontos:
            return []
        melhores = sorted(pontos, key=pontos.__getitem__, reverse=True)[:_CANDIDATOS_POR_CONSULTA * 3]
        pedidas = set(pesos)

        def _ordem(i: int) -> tuple:
            # Busca MANUAL: em empate, vem antes o nome com MENOS palavras
            # sobrando ("LUVA SOLDÁVEL ... DN20" antes de "LUVA PARA ELETRODUTO
            # SOLDÁVEL ... DN20" para "luva soldável 20mm") — o operador lê na
            # ordem em que vem. No lote quem ordena é a nota, depois.
            sobra = len(self._chaves_nome[i] - pedidas) if menos_sobra else 0
            return (-pontos[i], sobra, -fuzz.token_set_ratio(alvo, self._nomes[i]))
        return sorted(melhores, key=_ordem)[:_CANDIDATOS_POR_CONSULTA]

    # --- busca do lote -------------------------------------------------------
    def buscar(self, descricao: str, _log=None, idx_codigo: Optional[dict] = None) -> list:
        if not descricao or not descricao.strip():
            return []
        minimo = self._scraper._RELEVANCIA_MINIMA
        pedido = ranking.Pedido(descricao)
        consultas = [(conf, ranking.canon(normalizar_descricao(q)))
                     for conf, q in self._scraper._montar_camadas(descricao)]
        consultas.append(("variacao", pedido.produto))
        for confianca, consulta in consultas:
            notas = [(i,) + ranking.nota(pedido, self._produtos[i][1], self._nomes[i])
                     for i in self._candidatos(consulta)]
            relevantes = [x for x in notas if x[1] >= minimo]
            if _log is not None:
                from .diagnostico import LogQueryInterna
                _log.queries_textuais.append(LogQueryInterna(
                    nivel=confianca, query=consulta, n_brutos=len(notas),
                    n_passaram=len(relevantes),
                    melhor_relevancia=max((x[1] for x in notas), default=0.0),
                    parou_aqui=bool(relevantes)))
            if relevantes:
                return self._melhores(relevantes, confianca, idx_codigo)
        if _log is not None:
            _log.caiu_fallback = True
        return []

    def _melhores(self, relevantes: list, confianca: str, idx_codigo: Optional[dict]) -> list:
        """Ordena por nota (2 casas), medida sobrando e preço; corta os que a
        nota derrubou (substantivo/medida errados) e fica com as N melhores.
        Produto que o cliente já tem no catálogo (por código) vem primeiro."""
        minimo = self._scraper._RELEVANCIA_MINIMA * 0.8
        ordenados = sorted(
            (-round(valor, 2), sobra, self._produtos[i][4], i)
            for i, _rel, valor, sobra in relevantes if valor >= minimo)
        saida = [self._resultado(i, confianca) for _n, _s, _p, i in ordenados]
        saida = self._scraper._marcar_conhecidos(saida, idx_codigo)
        saida.sort(key=lambda r: not r.no_catalogo)        # estável: mantém a ordem da nota
        return saida[:config.API_MAX_OPCOES_POR_ITEM]

    def buscar_por_codigo(self, codigo: str) -> list:
        i = self._por_codigo.get(str(codigo or "").strip())
        return [self._resultado(i, "exato")] if i is not None else []

    def buscar_manual(self, termo: str, limite: int) -> list:
        """A barra "procurar no fornecedor": nome ou código, na ordem em que o
        operador vai ler (sem o corte de relevância, como a busca do site)."""
        alvo = normalizar_descricao(termo)
        if not alvo:
            return []
        if alvo in self._por_codigo:
            return [self._resultado(self._por_codigo[alvo], "variacao")]
        return [self._resultado(i, "variacao")
                for i in self._candidatos(ranking.canon(alvo), menos_sobra=True)[:max(1, limite)]]

    def __exit__(self, *_a) -> None:
        return None
