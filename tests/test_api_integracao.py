"""API de Integração dos fornecedores (Agile B2B, Q23): cópia do catálogo,
busca na cópia, encaixe no scraper e a tela de Configurações.

Sem rede: `_Cliente._pedir` é trocado por uma API de mentira que responde
como a real (formato visto em 2026-11-30: `{"meta": {...}, "data": [...]}`).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

from pregoes import api_integracao as api
from pregoes import config, credenciais, db, scraper
from pregoes.extrator import ItemExtraido

SEGREDO = "segredo-super-secreto-0123456789"

PRODUTOS = [
    {"id": "11", "codigo": "11", "nome": "LUVA SOLDÁVEL PLASTUBOS DN20", "ncm": "3917.40.90",
     "id_marca": "1", "unidade": "UN", "ativo": True},
    {"id": "12", "codigo": "12", "nome": "LUVA SOLDÁVEL PLASTUBOS DN25", "ncm": "39174090",
     "id_marca": "1", "unidade": "UN", "ativo": True},
    {"id": "13", "codigo": "13", "nome": "JOELHO 90 SOLDÁVEL AMANCO DN20", "ncm": "39174090",
     "id_marca": "2", "unidade": "UN", "ativo": True},
    {"id": "14", "codigo": "14", "nome": "FITA ISOLANTE THOMPSON 19MM X 20M", "ncm": "39191010",
     "id_marca": "3", "unidade": "UN", "ativo": True},
    {"id": "15", "codigo": "15", "nome": "PRODUTO INATIVO DN20", "ncm": None,
     "id_marca": "1", "unidade": "UN", "ativo": False},
    {"id": "16", "codigo": "16", "nome": "PRODUTO SEM PRECO DN20", "ncm": None,
     "id_marca": "1", "unidade": "UN", "ativo": True},
]
MARCAS = [{"id": "1", "nome": "PLASTUBOS "}, {"id": "2", "nome": "AMANCO WAVIN"},
          {"id": "3", "nome": "THOMPSON"}]
PRECOS = {"1": [{"id_produto": "11", "id_tabela_preco": "1", "preco1": 1.0, "ativo": True},
                {"id_produto": "12", "id_tabela_preco": "1", "preco1": 1.5, "ativo": True},
                {"id_produto": "13", "id_tabela_preco": "1", "preco1": 2.555, "ativo": True},
                {"id_produto": "14", "id_tabela_preco": "1", "preco1": 4.0, "ativo": True},
                {"id_produto": "15", "id_tabela_preco": "1", "preco1": 9.0, "ativo": True}],
          "2": [{"id_produto": "11", "id_tabela_preco": "2", "preco1": 7.0, "ativo": True}]}

TABELAS = [{"id": "10", "nome": "10 - BAHIA", "ativo": True},
           {"id": "2", "nome": "02 - PERNAMBUCO", "ativo": True},
           {"id": "1", "nome": "01 - PARAIBA (PB->PB)", "ativo": True},
           {"id": "33", "nome": "TESTE", "ativo": False}]


class _APIFalsa:
    """Responde como a API real; conta as chamadas e simula falhas."""

    def __init__(self):
        self.chamadas: list[tuple[str, str, dict]] = []
        self.falhas: dict[str, list[int]] = {}   # recurso → códigos HTTP a devolver antes
        self.logins = 0
        self.agentes: set[str] = set()

    def _erro(self, codigo):
        return urllib.error.HTTPError("u", codigo, "x", {}, BytesIO(b"{}"))

    def pedir(self, cliente, metodo, caminho, corpo=None, autenticado=True):
        self.agentes.add(api._user_agent())
        if caminho == "usuario/login":
            self.logins += 1
            if corpo["client_secret"] != SEGREDO:
                raise self._erro(401)
            return {"Token": f"tok{self.logins}", "RefreshToken": "r", "Expiration": "x"}
        url = urllib.parse.urlsplit(caminho)
        recurso = url.path.removeprefix("integracao/")
        q = dict(urllib.parse.parse_qsl(url.query))
        self.chamadas.append((metodo, recurso, q))
        fila = self.falhas.get(recurso.split("/")[0])
        if fila:
            raise self._erro(fila.pop(0))
        if recurso.startswith("tabelas_preco/"):
            if recurso.split("/")[1] not in PRECOS:
                return {"data": None}          # como a API real: 200 sem dados
            return {"data": {"id": recurso.split("/")[1], "nome": "01 - PARAIBA (PB->PB)"}}
        dados = {"marcas": MARCAS, "produtos": PRODUTOS, "tabelas_preco": TABELAS,
                 "produtos_tabelas_preco": PRECOS.get(q.get("id_tabela_preco"), [])}[recurso]
        limite = int(q.get("limit", 50))
        pagina = int(q.get("page", 1))
        paginas = max(1, -(-len(dados) // limite))
        return {"meta": {"page": pagina, "pages": paginas, "total": len(dados)},
                "data": dados[(pagina - 1) * limite: pagina * limite]}


@pytest.fixture
def base(tmp_path, monkeypatch):
    """Banco + credenciais isolados, API de mentira e sem esperas."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "pregoes.db")
    monkeypatch.setattr(credenciais, "CAMINHO", tmp_path / "credenciais.json")
    db.init_db(config.DB_PATH)
    falsa = _APIFalsa()
    monkeypatch.setattr(api._Cliente, "_pedir",
                        lambda self, *a, **kw: falsa.pedir(self, *a, **kw))
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    monkeypatch.setattr(api, "_POR_PAGINA", 2)          # força várias páginas
    credenciais.salvar_api("almeida", "cid", SEGREDO, "1", 20)
    scraper._sessoes_vivas.clear()
    yield falsa
    scraper._sessoes_vivas.clear()


def _catalogo():
    with db.get_conn() as conn:
        return {r["codigo"]: dict(r) for r in conn.execute("SELECT * FROM api_catalogo")}


# ============================== cópia =======================================

def test_copia_so_produtos_ativos_com_preco_na_tabela_do_cliente(base):
    assert api.sincronizar("almeida") == 4
    cat = _catalogo()
    assert sorted(cat) == ["11", "12", "13", "14"]          # sem o inativo, sem o sem preço
    assert cat["11"]["marca"] == "PLASTUBOS" and cat["11"]["ncm"] == "39174090"
    assert cat["11"]["preco_tabela"] == 1.0                  # preço CRU, sem desconto
    # só leitura, preços filtrados pela tabela 1, paginação seguida até o fim
    assert {m for m, _r, _q in base.chamadas} == {"GET"}
    assert {q.get("id_tabela_preco") for _m, r, q in base.chamadas
            if r == "produtos_tabelas_preco"} == {"1"}
    assert sum(1 for _m, r, _q in base.chamadas if r == "produtos") == 3
    copia = api.ultima_copia("almeida")
    assert copia["n_produtos"] == 4 and copia["tabela_preco"] == "1"
    assert not api.copia_vencida("almeida")


def test_copia_que_falha_no_meio_mantem_a_anterior(base):
    api.sincronizar("almeida")
    antes = api.ultima_copia("almeida")
    base.falhas["produtos"] = [500]
    with pytest.raises(api.ErroAPI, match="HTTP 500"):
        api.sincronizar("almeida")
    assert sorted(_catalogo()) == ["11", "12", "13", "14"]
    assert api.ultima_copia("almeida") == antes


def test_copia_vence_com_o_tempo_e_com_troca_de_tabela(base):
    api.sincronizar("almeida")
    assert not api.copia_vencida("almeida")
    credenciais.salvar_api("almeida", "cid", SEGREDO, "2", 20)
    assert api.copia_vencida("almeida")
    credenciais.salvar_api("almeida", "cid", SEGREDO, "1", 20)
    velha = (datetime.now(timezone.utc) - timedelta(hours=config.API_COPIA_VALIDADE_HORAS + 1))
    with db.get_conn() as conn:
        conn.execute("UPDATE api_copias SET concluida_em = ?",
                     (velha.strftime("%Y-%m-%d %H:%M:%S"),))
    assert api.copia_vencida("almeida")


def test_garantir_copia_segue_com_a_anterior_se_renovar_falhar(base):
    api.sincronizar("almeida")
    with db.get_conn() as conn:
        conn.execute("UPDATE api_copias SET concluida_em = '2000-01-01 00:00:00'")
    base.falhas["marcas"] = [503]
    api.garantir_copia("almeida")                           # não levanta
    assert len(_catalogo()) == 4


def test_garantir_copia_sem_copia_nenhuma_levanta(base):
    base.falhas["marcas"] = [503]
    with pytest.raises(api.ErroAPI):
        api.garantir_copia("almeida")


# ============================== cliente =====================================

def test_token_vencido_entra_de_novo_uma_vez(base):
    base.falhas["marcas"] = [401]
    api.sincronizar("almeida")
    assert base.logins == 2


def test_limite_de_taxa_espera_e_tenta_de_novo(base):
    base.falhas["marcas"] = [429, 429]
    assert api.sincronizar("almeida") == 4


def test_sem_permissao_vira_erro_claro_sem_o_segredo(base):
    base.falhas["produtos_tabelas_preco"] = [403]
    with pytest.raises(api.ErroAPI) as exc:
        api.sincronizar("almeida")
    assert "sem permissão" in str(exc.value) and SEGREDO not in str(exc.value)


def test_login_recusado(base):
    credenciais.salvar_api("almeida", "cid", "errado", "1", 20)
    with pytest.raises(api.ErroAPI, match="recusou o login"):
        api.testar("almeida")


def test_identifica_o_sistema_sem_fingir_navegador(base):
    api.testar("almeida")
    (agente,) = base.agentes
    assert agente.startswith("Pregoes-Integracao/") and "Mozilla" not in agente


def test_testar_devolve_a_tabela_e_o_total(base):
    assert api.testar("almeida") == {"tabela_nome": "01 - PARAIBA (PB->PB)",
                                     "total_produtos": len(PRODUTOS)}


def test_tabela_que_nao_existe_lista_as_da_loja(base):
    credenciais.salvar_api("dantas", "cid", SEGREDO, "7", 0)
    with pytest.raises(api.ErroAPI) as e:
        api.testar("dantas")
    assert str(e.value) == ("a tabela de preço 7 não existe nesta loja. As tabelas dela são: "
                            "1 = 01 - PARAIBA (PB->PB); 2 = 02 - PERNAMBUCO; 10 = 10 - BAHIA")


def test_tabela_que_nao_existe_sem_permissao_de_listar_avisa_assim_mesmo(base):
    api.testar("almeida")                       # a tabela 1 existe: segue como antes
    credenciais.salvar_api("dantas", "cid", SEGREDO, "7", 0)
    real = base.pedir

    def _sem_lista(cliente, metodo, caminho, *a, **kw):
        if caminho.startswith("integracao/tabelas_preco?"):
            raise base._erro(403)
        return real(cliente, metodo, caminho, *a, **kw)
    base.pedir = _sem_lista
    with pytest.raises(api.ErroAPI, match="a tabela de preço 7 não existe nesta loja$"):
        api.testar("dantas")

# ============================== busca na cópia ==============================

def test_preco_com_desconto_marca_ncm_e_link(base):
    api.sincronizar("almeida")
    (r,) = api.FornecedorAPI("almeida").buscar_por_codigo("13")
    assert r.preco == 2.04                                   # 2,555 × 0,80, 2 casas
    assert (r.marca, r.ncm, r.fornecedor, r.confianca) == ("AMANCO WAVIN", "39174090",
                                                           "almeida", "exato")
    assert r.url == ("https://www.almeidadistribuidor.com.br/"
                     "joelho-90-soldavel-amanco-dn20-13-1")


def test_busca_entende_mm_e_dn_como_a_mesma_medida(base):
    api.sincronizar("almeida")
    achados = api.FornecedorAPI("almeida").buscar("LUVA SOLDAVEL 20MM")
    assert achados and achados[0].codigo_fornecedor == "11"
    assert "12" not in [r.codigo_fornecedor for r in achados[:1]]


def test_busca_manual_poe_primeiro_o_nome_mais_enxuto(base, monkeypatch):
    produtos = PRODUTOS + [{"id": "17", "codigo": "17", "ncm": None, "id_marca": "1",
                            "unidade": "UN", "ativo": True,
                            "nome": "LUVA PARA ELETRODUTO SOLDÁVEL AMANCO DN20"}]
    import sys
    monkeypatch.setattr(sys.modules[__name__], "PRODUTOS", produtos)
    PRECOS["1"].append({"id_produto": "17", "id_tabela_preco": "1", "preco1": 0.5, "ativo": True})
    try:
        api.sincronizar("almeida")
        achados = api.FornecedorAPI("almeida").buscar_manual("luva soldavel 20mm", 10)
        assert [r.codigo_fornecedor for r in achados][:2] == ["11", "17"]
        assert api.FornecedorAPI("almeida").buscar_manual("17", 10)[0].codigo_fornecedor == "17"
    finally:
        PRECOS["1"].pop()


def _com_produtos(monkeypatch, extras):
    """Acrescenta produtos (nome, preço) ao catálogo da API de mentira."""
    import sys
    produtos, precos = list(PRODUTOS), dict(PRECOS)
    precos["1"] = list(PRECOS["1"])
    for k, (nome, preco) in enumerate(extras, start=100):
        produtos.append({"id": str(k), "codigo": str(k), "nome": nome, "ncm": None,
                         "id_marca": "1", "unidade": "UN", "ativo": True})
        precos["1"].append({"id_produto": str(k), "id_tabela_preco": "1",
                            "preco1": preco, "ativo": True})
    monkeypatch.setattr(sys.modules[__name__], "PRODUTOS", produtos)
    monkeypatch.setattr(sys.modules[__name__], "PRECOS", precos)
    api.sincronizar("almeida")
    return api.FornecedorAPI("almeida")


def test_busca_acha_pelo_vocabulario_da_loja(base, monkeypatch):
    """Casos reais: o operador achava à mão o que a busca não trazia."""
    f = _com_produtos(monkeypatch, [
        ("TUBO PARA ÁGUA FRIA NORDEPLAST CL 12 DN32 6M", 30.0),     # = tubo soldável
        ("ASSENTO HERC SANITÁRIO ECONÔMICO PRATICO BEGE", 20.0),    # = tampa de vaso
        ("CAP ESGOTO PLASTILIT DN100", 5.0),
        ("TÊ SOLDÁVEL AMANCO DN75", 40.0)])
    nome = lambda desc: [r.descricao_encontrada for r in f.buscar(desc)][:1]
    assert nome("cano soldavel de 32mm vara c/ 6m") == ["TUBO PARA ÁGUA FRIA NORDEPLAST CL 12 DN32 6M"]
    assert nome("tampa para vaso sanitario") == ["ASSENTO HERC SANITÁRIO ECONÔMICO PRATICO BEGE"]
    assert nome("CAP ESG 100MM .") == ["CAP ESGOTO PLASTILIT DN100"]          # abreviação
    assert nome("te pvc de 75mm") == ["TÊ SOLDÁVEL AMANCO DN75"]


def test_busca_poe_a_medida_certa_na_frente_da_mais_barata(base, monkeypatch):
    f = _com_produtos(monkeypatch, [
        ("BUCHA REDUÇÃO CURTA SOLDÁVEL CORR PLASTIK DN25X20", 0.20),
        ("BUCHA REDUÇÃO LONGA SOLDÁVEL PLASTUBOS DN50X32", 2.75),
        ("BUCHA REDUÇÃO LONGA SOLDÁVEL AMANCO DN50X32", 3.10)])
    achados = [r.descricao_encontrada for r in f.buscar("reducao soldavel de 50 p/ 32")]
    assert achados[:2] == ["BUCHA REDUÇÃO LONGA SOLDÁVEL PLASTUBOS DN50X32",
                           "BUCHA REDUÇÃO LONGA SOLDÁVEL AMANCO DN50X32"]


def test_busca_mostra_ate_8_opcoes_e_o_que_ja_e_do_cliente_primeiro(base, monkeypatch):
    from pregoes.matcher import ProdutoCatalogo
    f = _com_produtos(monkeypatch, [(f"REGISTRO ESFERA SOLDÁVEL MARCA{k} DN25", 5.0 + k)
                                    for k in range(12)])
    achados = f.buscar("registro esfera soldavel 25mm")
    assert len(achados) == config.API_MAX_OPCOES_POR_ITEM == 8
    assert [r.preco for r in achados] == sorted(r.preco for r in achados)      # iguais: mais barato 1º
    conhecido = achados[5].codigo_fornecedor
    idx = {("almeida", conhecido): ProdutoCatalogo(
        produto_id=7, descricao_canonica="registro do cliente", marca=None,
        codigo_almeida=conhecido, codigo_dantas=None, unidade_padrao="UN")}
    com = f.buscar("registro esfera soldavel 25mm", idx_codigo=idx)
    assert com[0].codigo_fornecedor == conhecido and com[0].no_catalogo


def test_busca_sem_nada_parecido_volta_vazia(base):
    api.sincronizar("almeida")
    assert api.FornecedorAPI("almeida").buscar("CIMENTO CP II 50KG") == []


def test_sem_copia_avisa(base):
    with pytest.raises(api.ErroAPI, match="ainda não foi copiado"):
        api.FornecedorAPI("almeida")


def test_instancia_fica_velha_quando_muda_a_copia_ou_o_desconto(base):
    api.sincronizar("almeida")
    f = api.FornecedorAPI("almeida")
    assert f.atual(validade=True)
    credenciais.salvar_api("almeida", "cid", SEGREDO, "1", 10)
    assert not f.atual(validade=False)
    credenciais.salvar_api("almeida", "cid", SEGREDO, "1", 20)
    assert f.atual(validade=False)
    with db.get_conn() as conn:
        conn.execute("UPDATE api_copias SET concluida_em = '2099-01-01 00:00:00'")
    assert not f.atual(validade=False)


# ============================== encaixe no scraper ==========================

class _NaoPodeAbrirSite:
    def __init__(self, *a, **kw):
        raise AssertionError("com a API ligada o site não pode ser aberto")


def test_sessao_do_fornecedor_com_api_nao_abre_o_site(base, monkeypatch):
    monkeypatch.setattr(scraper, "AlmeidaDistribuidor", _NaoPodeAbrirSite)
    forn = scraper._obter_sessao_viva("almeida")              # copia na hora (não havia)
    assert isinstance(forn, api.FornecedorAPI) and len(_catalogo()) == 4
    assert scraper._obter_sessao_viva("almeida") is forn       # reusa
    credenciais.salvar_api("almeida", "cid", SEGREDO, "1", 25)
    assert scraper._obter_sessao_viva("almeida") is not forn   # desconto mudou: recarrega


def test_busca_manual_usa_a_copia_e_nunca_renova(base, monkeypatch):
    api.sincronizar("almeida")
    with db.get_conn() as conn:
        conn.execute("UPDATE api_copias SET concluida_em = '2000-01-01 00:00:00'")
    n_antes = len(base.chamadas)
    monkeypatch.setattr(scraper, "AlmeidaDistribuidor", _NaoPodeAbrirSite)
    achados = scraper._buscar_no_site("almeida", "fita isolante", 10)
    assert [r.codigo_fornecedor for r in achados][:1] == ["14"]
    assert scraper._buscar_no_site("almeida", "14", 10)[0].codigo_fornecedor == "14"
    assert len(base.chamadas) == n_antes                       # nenhuma chamada à API


def test_lote_com_api_nao_usa_o_cache_de_precos_do_site(base, monkeypatch):
    # o lote apaga o cache quando a versão da busca muda; aqui ele tem de ficar
    monkeypatch.setattr(scraper, "_invalidar_cache_se_versao_mudou", lambda conn: None)
    api.sincronizar("almeida")
    from pregoes.normalizador import normalizar_descricao
    lixo = json.dumps([{"descricao_encontrada": "PREÇO VELHO DO SITE", "marca": "X",
                        "preco": 999.0, "codigo_fornecedor": "99", "confianca": "exato",
                        "fornecedor": "almeida"}])
    with db.get_conn() as conn:
        db.cache_gravar(conn, normalizar_descricao("FITA ISOLANTE 19MM X 20M"), "almeida", lixo)
    item = ItemExtraido(item_numero=1, descricao="FITA ISOLANTE 19MM X 20M",
                        unidade="UN", quantidade=1.0)
    lote = scraper.buscar_precos_para_itens([item], [api.FornecedorAPI("almeida")],
                                            usar_llm_judge=False, usar_catalogo=False)
    (r,) = lote.resultados[0][:1]
    assert (r.codigo_fornecedor, r.preco) == ("14", 3.2)
    assert lote.cache_hits == 0
    with db.get_conn() as conn:                                # e não grava por cima
        assert conn.execute("SELECT COUNT(*) FROM precos_cache_descricao").fetchone()[0] == 1


def test_fornecedor_so_com_api_conta_como_configurado(base):
    assert credenciais.carregar("almeida") is None
    assert credenciais.fornecedor_configurado("almeida")
    assert not credenciais.fornecedor_configurado("dantas")
    credenciais.remover_api("almeida")
    assert not credenciais.fornecedor_configurado("almeida")


# ============================== Configurações (web) =========================

def test_tela_salva_testa_e_copia(web, monkeypatch):
    from pregoes.web import tarefas
    monkeypatch.setattr(api, "testar", lambda f: {"tabela_nome": "01 - PARAIBA (PB->PB)",
                                                  "total_produtos": 30946})
    copias = []
    monkeypatch.setattr(api, "sincronizar", lambda f, progresso=None: copias.append(f) or 7)
    r = web.post("/configuracoes/api", json={"fornecedor": "almeida", "acao": "salvar",
                                             "client_id": "cid", "client_secret": SEGREDO,
                                             "tabela": "1", "desconto": "20"})
    assert r.status_code == 200, r.text
    assert "01 - PARAIBA (PB-&gt;PB)" in r.text and "30.946" in r.text
    assert credenciais.carregar_api("almeida")["desconto_pct"] == 20
    for _ in range(200):
        if copias and tarefas.ativa("api-almeida", None) is None:
            break
        __import__("time").sleep(0.01)
    assert copias == ["almeida"]
    pagina = web.get("/configuracoes?aba=almeida").text
    assert "API de Integração da Almeida" in pagina and SEGREDO not in pagina
    # segredo em branco = mantém o salvo
    web.post("/configuracoes/api", json={"fornecedor": "almeida", "acao": "salvar",
                                         "client_id": "cid", "client_secret": "",
                                         "tabela": "1", "desconto": "15,5"})
    assert credenciais.carregar_api("almeida")["client_secret"] == SEGREDO
    assert credenciais.carregar_api("almeida")["desconto_pct"] == 15.5


def test_tela_da_dantas_nao_sugere_o_desconto_da_almeida(web):
    assert 'name="desconto" value="20"' in web.get("/configuracoes?aba=almeida").text
    credenciais.remover_api("almeida")
    assert 'name="desconto" value="20"' in web.get("/configuracoes?aba=almeida").text
    dantas = web.get("/configuracoes?aba=dantas").text
    assert 'name="desconto" value="0"' in dantas and "mostra as tabelas da loja" in dantas


def test_tela_nao_guarda_chave_que_a_api_recusa(web, monkeypatch):
    credenciais.salvar_api("almeida", "cid-bom", SEGREDO, "1", 20)

    def _recusa(f):
        raise api.ErroAPI(f"a API recusou o login (HTTP 401) {SEGREDO}x")
    monkeypatch.setattr(api, "testar", _recusa)
    r = web.post("/configuracoes/api", json={"fornecedor": "almeida", "acao": "salvar",
                                             "client_id": "cid-novo", "client_secret": SEGREDO + "x",
                                             "tabela": "1", "desconto": "20"})
    assert "A API não aceitou" in r.text and SEGREDO not in r.text
    assert credenciais.carregar_api("almeida")["client_id"] == "cid-bom"


@pytest.mark.parametrize("dados, erro", [
    ({"client_id": "", "client_secret": "s", "tabela": "1", "desconto": "20"}, "Preencha"),
    ({"client_id": "c", "client_secret": "s", "tabela": "um", "desconto": "20"}, "Preencha"),
    ({"client_id": "c", "client_secret": "s", "tabela": "1", "desconto": "abc"}, "número"),
    ({"client_id": "c", "client_secret": "s", "tabela": "1", "desconto": "100"}, "entre 0 e 99"),
])
def test_tela_valida_os_campos(web, dados, erro):
    r = web.post("/configuracoes/api", json={"fornecedor": "almeida", "acao": "salvar", **dados})
    assert erro in r.text and credenciais.carregar_api("almeida") is None


def test_tela_desliga_a_api(web):
    credenciais.salvar_api("almeida", "cid", SEGREDO, "1", 20)
    r = web.post("/configuracoes/api", json={"fornecedor": "almeida", "acao": "desligar"})
    assert "volta a usar o site" in r.text
    assert credenciais.carregar_api("almeida") is None
