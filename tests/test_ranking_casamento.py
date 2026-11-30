"""Nota de casamento pedido × produto (`pregoes.ranking`, 2026-11-30).

Os exemplos são casos REAIS dos editais e do catálogo da Almeida em que a
ordem antiga (relevância, depois menor preço) punha em 1º o produto errado.
"""
from __future__ import annotations

import doctest

import pytest

from pregoes import ranking
from pregoes.scraper import ResultadoBusca
from pregoes.web import regras_selecao as regras


def _valor(pedido: str, nome: str) -> float:
    return ranking.nota(ranking.Pedido(pedido), nome)[1]


def test_exemplos_do_modulo():
    assert doctest.testmod(ranking).failed == 0


# ------------------------------ vocabulário --------------------------------

@pytest.mark.parametrize("texto, esperado", [
    ("te soldavel amanco dn75", "te soldavel amanco 75mm"),
    ("bucha reducao esgoto plastubos dn50x40", "bucha reducao esgoto plastubos 50mm x 40"),
    ("cano soldavel de 32mm", "tubo soldavel de 32mm"),
    ("tubo para agua fria nordeplast dn25 6m", "tubo soldavel nordeplast 25mm 6m"),
    ("tampa plastica p/ vaso sanitario", "assento sanitario"),
    ("vaso sanitario c/ caixa acoplada", "bacia sanitaria c/ caixa acoplada"),
    ("fechadura wc cr", "fechadura banheiro cr"),
    ("sifao sanfonado tripla saida", "sifao extensivo triplo"),
    ("disjuntor trip. preto 50a", "disjuntor tripolar preto 50a"),
    ("bucha para parafuso s10", "bucha para parafuso n°10"),
    ("caixa dagua 3000 litros", "caixa d'agua 3000l"),
])
def test_vocabulario_comum(texto, esperado):
    assert ranking.canon(texto) == esperado


def test_cano_so_vira_tubo_quando_e_o_produto():
    # "luva de raspa cano curto" é luva de segurança, não conexão de tubo
    assert ranking.canon("luvas raspa cano curto") == "luvas raspa cano curto"


# ------------------------------ medidas -------------------------------------

def test_medidas_sem_unidade_casam_com_dn():
    pedido = "reducao de 100 x 75 esgoto."
    certa = "REDUÇÃO EXCÊNTRICA ESGOTO AMANCO DN100X75"
    errada = "BUCHA REDUÇÃO ESGOTO PLASTUBOS DN50X40"        # mais barata, medida errada
    assert _valor(pedido, certa) > _valor(pedido, errada)


@pytest.mark.parametrize("pedido, certa, errada", [
    ("cabo flex 6.00mm nrm 750v", "CABO FLEXÍVEL COBRECOM 6MM² AMARELO 450/750V ROLO COM 100 METROS",
     "CABO FLEXÍVEL COBRECOM 1.5MM² VERMELHO 450/750V ROLO COM 100 METROS"),
    ("lixa ferro 36", "LIXA FERRO TIGRE GRÃO 36 REF:700 PACOTE COM 25",
     "LIXA FERRO BOSCH GRÃO 320 PACOTE COM 25"),
    ("joelho azul lat 20 x 1/2", "JOELHO REBOUÇAS BUCHA LATÃO AZUL 20X1/2",
     "JOELHO REBOUÇAS BUCHA LATÃO AZUL 25X1/2"),
    ("tomada sobrepor 20 a.", "ROMAZI SIST-X SOBREPOR JERI 1 TOMADA 2P+T BRANCA 20A",
     "TOMADA SOBREPOR LUSTER 2P+T 10A CINZA"),
    ("chave combinada n26", "Chave Combinada 26mm Tramontina Master Cromada",
     "Chave Combinada Nove54 7mm Aço Carbono"),
])
def test_medida_do_pedido_vence_o_mais_barato(pedido, certa, errada):
    assert _valor(pedido, certa) > _valor(pedido, errada)


def test_medida_sobrando_desempata():
    pedido = "te pvc de 75mm"
    te = ranking.ordem_casamento(pedido, "TÊ ESGOTO PLASTUBOS DN75")
    reducao = ranking.ordem_casamento(pedido, "TÊ ESGOTO REDUCÃO PLASTUBOS DN 75X50")
    assert te < reducao


def test_quantidade_da_embalagem_nao_e_medida_sobrando():
    assert ranking.ordem_casamento("lixa ferro 100", "LIXA FERRO TIGRE GRÃO 100 PACOTE COM 25")[1] == 0


def test_numero_de_referencia_nao_e_medida_sobrando():
    # caso real: a Tigre (mais barata) perdia para a Bosch por causa do "REF:700"
    tigre = ranking.ordem_casamento("lixa ferro 36", "LIXA FERRO TIGRE GRÃO 36 REF:700 PACOTE COM 25")
    bosch = ranking.ordem_casamento("lixa ferro 36", "LIXA FERRO BOSCH GRÃO 36 PACOTE COM 25")
    assert tigre == bosch


def test_sem_nenhuma_medida_do_pedido_a_sobra_nao_decide():
    # caso real (pregão 51 de Guarabira): vencia a "para fluorescente", R$ 36
    pedido = "ABRACADEIRA DE ACO 12-20 COM NORMA ABNT"
    aco = ranking.ordem_casamento(pedido, "ABRACADEIRA TRAMONTINA DE ACO GALVANIZADO TIPO D 3/4")
    fluor = ranking.ordem_casamento(pedido, "ABRAÇADEIRA DE AÇO PARA FLUORESCENTE T05 DECORLUX C/100")
    assert aco[1] == fluor[1] == 0 and aco <= fluor


def test_lado_da_porta_casa_com_o_cadastro():
    pedido = "Porta de aluminio veneziana 80x210 com vidro, BCA esquerda."
    esq = _valor(pedido, "PORTA DE ALUMÍNIO QUALITY VENEZIANA HOME LADO ESQUERDO 80X2.10")
    dir_ = _valor(pedido, "PORTA DE ALUMÍNIO QUALITY VENEZIANA HOME LADO DIREITO 80X2.10")
    assert esq > dir_


def test_pedido_sem_medida_nao_muda_a_relevancia():
    from pregoes.normalizador import relevancia
    pedido, nome = "FITA ISOLANTE", "FITA ISOLANTE THOMPSON 19MM X 20M"
    assert _valor(pedido, nome) == pytest.approx(relevancia(pedido, nome))


# ------------------------------ substantivo ---------------------------------

def test_outro_produto_com_o_mesmo_material_cai():
    pedido = "talhadeira de aco forjado 250x18 mm"
    assert _valor(pedido, "TALHADEIRA DE AÇO MOMFORT CHATA 5/16X12") > _valor(
        pedido, "CHAVE DE RODA TIPO CRUZ TRAMONTINA COM CORPO FORJADO EM AÇO")


def test_segunda_palavra_vale_como_nome_do_produto():
    # "cola silicone" é vendido como "SILICONE ..."; "alicate rebitador" como "REBITADOR ..."
    rel, valor, _ = ranking.nota(ranking.Pedido("COLA SILICONE 280G"),
                                 "SILICONE ACÉTICO MULTIUSO POLYSTIC INCOLOR 280G")
    assert valor == pytest.approx(rel * 0.9)


def test_embalagem_na_frente_nao_e_o_produto():
    assert ranking.Pedido("sacos textura filler rustica 20kg").cabeca == "textura"
    assert ranking.Pedido("caixa d'agua 500l").cabeca == "caixa"


# ------------------------------ escolha padrão -------------------------------

def _r(nome, preco, cod):
    return ResultadoBusca(nome, "M", preco, cod, "exato", "almeida")


def test_escolha_padrao_prefere_a_medida_certa_ao_mais_barato():
    opcoes = [_r("BUCHA REDUÇÃO CURTA SOLDÁVEL CORR PLASTIK DN25X20", 0.23, "barata"),
              _r("BUCHA REDUÇÃO LONGA SOLDÁVEL PLASTUBOS DN50X32", 2.75, "certa")]
    assert regras.melhor_opcao("reducao de 50 p/ 32", opcoes).codigo_fornecedor == "certa"


def test_escolha_padrao_entre_iguais_continua_no_mais_barato():
    opcoes = [_r("LUVA SOLDÁVEL AMANCO DN25", 0.90, "cara"),
              _r("LUVA SOLDÁVEL PLASTUBOS DN25", 0.40, "barata")]
    assert regras.melhor_opcao("luva soldavel 25mm", opcoes).codigo_fornecedor == "barata"


def test_escolha_anterior_do_operador_continua_vencendo():
    from dataclasses import replace
    opcoes = [_r("LUVA SOLDÁVEL PLASTUBOS DN25", 0.40, "barata"),
              replace(_r("LUVA SOLDÁVEL AMANCO DN32", 0.90, "aprendida"), veio_por_aprendizado=True)]
    assert regras.melhor_opcao("luva soldavel 25mm", opcoes).codigo_fornecedor == "aprendida"
