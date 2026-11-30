"""
Sinais de re-ranking para a SELEÇÃO DO DEFAULT (qual candidato fica
pré-selecionado na tela de busca). Puro e testável — sem Streamlit nem DB.

Por que existe: o default era ordenado só por relevância textual + preço, e
ignorava o código/modelo que o edital pede. Ex.: "CILINDRO ... 803/1401"
defaultava no SOPRANO (relevância alta, mas sem o 803) em vez do candidato que
carrega o 803. Este módulo dá o sinal "casou o código forte do edital", usado
como 1º critério de ordenação. É deliberadamente CONSERVADOR: só dispara com
casamento literal de número >= 3 dígitos; sem isso, o bônus é 0 para todos os
candidatos e a ordenação cai exatamente no comportamento anterior.
"""
from __future__ import annotations

import re

_RE_NUM = re.compile(r"\d+")


def codigos_fortes(texto: str | None) -> set[str]:
    """Tokens numéricos DISTINTIVOS (>= 3 dígitos) — códigos/modelos do edital
    ('803', '1401', '750'). Ignora 1-2 dígitos (quantidade, '10A', '52mm'),
    que casariam por acaso e gerariam ruído de ordenação."""
    return {n for n in _RE_NUM.findall(texto or "") if len(n) >= 3}


def bonus_codigo(item_desc: str | None, cand_desc: str | None) -> int:
    """Quantos códigos fortes do edital aparecem no candidato.

    Sinal forte e RARO: só é > 0 quando há casamento literal de modelo/código
    (>= 3 dígitos) entre edital e candidato. Quando NENHUM candidato casa, o
    bônus é 0 para todos e a ordenação do default fica idêntica à anterior
    (relevância, depois preço) — mudança nula fora desses casos.
    """
    return len(codigos_fortes(item_desc) & codigos_fortes(cand_desc))


# ==========================================================================
# Nota de casamento pedido × produto (2026-11-30)
# ==========================================================================
# A `relevancia()` satura em 1,0 para muitos candidatos; o desempate era o
# menor preço, e o 1º vinha com a medida errada ("redução 100 x 75" → bucha
# DN50X40; "cabo flex 6mm" → cabo 1,5mm²). Medido em 600 escolhas que os
# operadores aceitaram em planilhas (gabarito do servidor, nov/2026) e em
# 1.753 descrições de editais reais, com 1/3 separado como controle:
#   - 1º resultado com TODAS as medidas do pedido: 52% → 73%;
#   - escolhas em que o operador TROCOU o padrão antigo: o produto escolhido
#     aparece em 1º em 11% (antes 5%) e entre as opções em 60% (antes 48%);
#   - padrões que o operador manteve: 84% continuam em 1º.
# Três sinais, todos sobre o texto (servem para qualquer fornecedor):
#   1. vocabulário da loja (`canon`): DN25 = 25mm, "1|2" = 1/2, e sinônimos
#      que os operadores resolviam à mão (tubo soldável = "tubo para água
#      fria", tampa de vaso = assento, wc = banheiro…);
#   2. medidas do pedido presentes no nome, sem depender de unidade
#      (`numeros`): "100 x 75" casa "DN100X75";
#   3. o substantivo do pedido tem de ser o do produto ("talhadeira" não é
#      "chave de roda" só porque as duas são de aço forjado).

_TROCAS = (
    (re.compile(r"(?<=\d)\|(?=\d)"), "/"),                       # "1|2" do PDF = 1/2
    (re.compile(r"\bd[ `´']?agua\b"), "d'agua"),
    (re.compile(r"\bdn\s*(\d+(?:\.\d+)?)\s*x\s*(\d)"), r"\1mm x \2"),
    (re.compile(r"\bdn\s*(\d+(?:\.\d+)?)\b"), r"\1mm"),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:lts?|litros?)\b"), r"\1l"),
    (re.compile(r"\barga massa\b"), "argamassa"),
)
# Sinônimos tirados dos casos em que o operador escolheu à mão um produto que
# a busca não trazia. Lista curta de propósito: cada linha tem caso real.
_SINONIMOS = (
    (re.compile(r"^canos?\b"), "tubo"),              # só como substantivo ("luva cano curto" não)
    (re.compile(r"\btubo (?:para|p/) agua fria\b"), "tubo soldavel"),
    (re.compile(r"\btampa (?:plastica )?(?:para |p/ |de )?(?:vaso|bacia)(?: sanitari[oa])?\b"),
     "assento sanitario"),
    (re.compile(r"\bvaso sanitario\b"), "bacia sanitaria"),
    (re.compile(r"\bwc\b"), "banheiro"),
    (re.compile(r"\bsanfonad[oa]\b"), "extensivo"),
    (re.compile(r"\btripl[ao] saida\b"), "triplo"),
    (re.compile(r"\bdupl[ao] saida\b"), "duplo"),
    (re.compile(r"\bmonopolar\b"), "unipolar"),
    (re.compile(r"\btrip\.(?=\s|$)"), "tripolar"),
    (re.compile(r"\bbip\.(?=\s|$)"), "bipolar"),
    (re.compile(r"\bmonop?\.(?=\s|$)"), "unipolar"),
    (re.compile(r"\besquerd[ao]\b"), "esquerdo"),    # porta "esquerda" × "LADO ESQUERDO"
    (re.compile(r"\bdireit[ao]\b"), "direito"),
)
_BUCHA_N = re.compile(r"\b(?:s|n|no|nº|n°|n\.)\s?(\d{1,2})\b")   # bucha "s10" = nº 10
_ESPACOS = re.compile(r"\s+")


def canon(texto_normalizado: str) -> str:
    """Texto (já passado por `normalizar_descricao`) no vocabulário comum a
    pedido e cadastro. NÃO substitui a normalização: as chaves do aprendizado
    e do cache continuam sendo as de `normalizar_descricao`.

    >>> canon("te soldavel amanco dn75")
    'te soldavel amanco 75mm'
    >>> canon("cano soldavel de 32mm vara c/ 6m")
    'tubo soldavel de 32mm vara c/ 6m'
    >>> canon("tubo para agua fria nordeplast cl 12 dn32 6m")
    'tubo soldavel nordeplast cl 12 32mm 6m'
    >>> canon("luvas raspa cano curto")
    'luvas raspa cano curto'
    >>> canon("torneira 1|2")
    'torneira 1/2'
    """
    t = texto_normalizado or ""
    for padrao, novo in _TROCAS:
        t = padrao.sub(novo, t)
    for padrao, novo in _SINONIMOS:
        t = padrao.sub(novo, t)
    if "bucha" in t:
        t = _BUCHA_N.sub(r"n°\1", t)
    return _ESPACOS.sub(" ", t).strip()


_RE_FRACAO = re.compile(r"\d+(?:\.\d+)?/\d+")
_RE_NUMERO = re.compile(
    r"(?<![\w/.])(\d+(?:\.\d+)?)(?=(?:mm2?|cm|m|mt|a|w|v|kv|l|kg|g|ml|hp|cc|k)?\b)")
_RE_N_NUMERO = re.compile(r"\bn[°ºo.]?\s?(\d{1,3})\b")            # "n26", "n°10"
_RE_X = re.compile(r"(?<=\d)\s*x\s*(?=\d)")
# Quantidade da EMBALAGEM no nome do produto ("PACOTE C/500", "ROLO COM 100
# METROS") e número de REFERÊNCIA ("REF:700"): não são medida do produto —
# ficam fora da conta de "medida sobrando".
_RE_EMBALAGEM = re.compile(
    r"\bref[:. ]\s*\d+\b|"
    r"\b(?:c/|com|pacote|pct|rolo|caixa|cx|cartela|embalagem|balde|galao|lata|saco)"
    r"\s*(?:c/|com|de)?\s*\d+(?:\.\d+)?\s*(?:und|un|unid|pecas|pcs|metros?|m|mt|kg|g|l|ml)?\b")


def numeros(texto_canon: str, sem_embalagem: bool = False) -> frozenset[str]:
    """Os números de medida de um texto canônico, sem a unidade: frações
    inteiras ('1/2', '1.1/2') e valores ('100', '2.5').

    >>> sorted(numeros("reducao de 100 x 75 esgoto."))
    ['100', '75']
    >>> sorted(numeros("bucha reducao esgoto plastubos 50mm x 40"))
    ['40', '50']
    >>> sorted(numeros("adaptador 50x1.1/2"))
    ['1.1/2', '50']
    >>> sorted(numeros("chave combinada n26"))
    ['26']
    >>> sorted(numeros("lixa ferro tigre grao 36 pacote com 25", sem_embalagem=True))
    ['36']
    """
    t = _RE_N_NUMERO.sub(r" \1 ", texto_canon or "")
    if sem_embalagem:
        t = _RE_EMBALAGEM.sub(" ", t)
    t = _RE_X.sub(" x ", t)
    achados = set(_RE_FRACAO.findall(t))
    t = _RE_FRACAO.sub(" ", t)
    for v in _RE_NUMERO.findall(t):
        achados.add(v.rstrip("0").rstrip(".") if "." in v else str(int(v)))
    return frozenset(achados)


PALAVRAS_VAZIAS = frozenset("de da do das dos para com sem e em a o x c/ p/ por".split())
# Abrem a descrição mas não são o produto ("SACOS textura rústica 20kg").
_EMBALAGENS = frozenset("kit jogo conjunto saco sacos rolo rolos peca pecas pct par pares "
                        "lata galao balde barra metro metros unidade cx".split())
_SO_MATERIAL = frozenset("pvc ferro madeira latao aluminio nylon borracha vidro couro zinco "
                         "cobre bronze".split())


def _mesma_palavra(a: str, b: str) -> bool:
    """Igual a menos de plural/abreviação: luvas~luva, sold~soldavel."""
    a, b = a.strip(".,"), b.strip(".,")
    return a == b or (len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)))


class Pedido:
    """O lado do edital, calculado uma vez por item (as notas de dezenas de
    candidatos reaproveitam)."""

    __slots__ = ("descricao", "produto", "numeros", "cabeca", "cabeca2")

    def __init__(self, descricao: str):
        from .normalizador import (_ATRIBUTOS_GENERICOS, normalizar_descricao,
                                   sem_texto_contratual)
        self.descricao = descricao or ""
        self.produto = canon(sem_texto_contratual(normalizar_descricao(self.descricao)))
        self.numeros = numeros(self.produto)
        palavras = [t.strip(".,") for t in self.produto.split()
                    if t not in PALAVRAS_VAZIAS and not t[0].isdigit()]
        palavras = [t for t in palavras if t]
        nomes = [t for t in palavras if t not in _EMBALAGENS] or palavras
        self.cabeca = nomes[0] if nomes else ""
        # A 2ª palavra vale como nome do produto ("cola SILICONE", "alicate
        # REBITADOR") se não for só material/cor ("talhadeira de AÇO").
        segunda = nomes[1] if len(nomes) > 1 else ""
        self.cabeca2 = segunda if (len(segunda) >= 4 and segunda not in _SO_MATERIAL
                                   and segunda not in _ATRIBUTOS_GENERICOS) else ""


def nota(pedido: Pedido, nome: str, nome_canon: str | None = None) -> tuple[float, float, int]:
    """`(relevância, nota, sobra)` de um produto para o pedido.

    relevância: a de sempre (`normalizador.relevancia`), no melhor entre o
        texto original e o vocabulário comum — é ela que passa o corte mínimo;
    nota: relevância × medidas do pedido presentes (até −20%) × substantivo
        (o do pedido abre o nome: ×1; aparece depois ou só a 2ª palavra abre:
        ×0,9; não aparece: ×0,6);
    sobra: quantas medidas do produto o pedido NÃO citou (0–2), contadas só
        quando alguma medida do pedido bate; para desempate — "tê 75" prefere
        TÊ DN75 a TÊ REDUÇÃO DN75X50."""
    from .normalizador import normalizar_descricao, relevancia
    if nome_canon is None:
        nome_canon = canon(normalizar_descricao(nome))
    rel = max(relevancia(pedido.descricao, nome), relevancia(pedido.produto, nome_canon))
    valor = rel
    sobra = 0
    if pedido.numeros:
        batem = len(pedido.numeros & numeros(nome_canon))
        valor *= 0.8 + 0.2 * batem / len(pedido.numeros)
        # Só entre produtos que TÊM alguma medida do pedido: sem nenhuma, os
        # números do nome são outra coisa e não devem decidir (caso real:
        # "abraçadeira aço 12–20" preferia a de fluorescente à de aço 3/4).
        if batem:
            sobra = min(len(numeros(nome_canon, sem_embalagem=True) - pedido.numeros), 2)
    if pedido.cabeca:
        palavras = nome_canon.split()
        pos = next((k for k, t in enumerate(palavras) if _mesma_palavra(pedido.cabeca, t)), None)
        if pos is not None:
            valor *= 1.0 if pos <= 2 else 0.9
        elif pedido.cabeca2 and any(_mesma_palavra(pedido.cabeca2, t) for t in palavras[:3]):
            valor *= 0.9
        else:
            valor *= 0.6
    return rel, valor, sobra


_pedidos: dict[str, Pedido] = {}


def ordem_casamento(item_desc: str | None, cand_desc: str | None) -> tuple[float, int]:
    """Chave de ordenação (menor vence) de um candidato para o item: nota de
    casamento (2 casas) e medidas sobrando. Usada na escolha padrão."""
    desc = item_desc or ""
    pedido = _pedidos.get(desc)
    if pedido is None:
        if len(_pedidos) > 4000:
            _pedidos.clear()
        pedido = _pedidos[desc] = Pedido(desc)
    _rel, valor, sobra = nota(pedido, cand_desc or "")
    return (-round(valor, 2), sobra)
