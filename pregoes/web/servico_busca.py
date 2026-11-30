"""A busca de preços em lote como TAREFA DO SERVIDOR (tipo "busca").

Porta de `_executar_busca` (pregoes/ui/app.py L1772-2085) sem tela: o
progresso vai para a `Tarefa` (a página só pergunta como ela está) e o
resultado é gravado no rascunho do pregão no fim, de uma vez, sob
`trava(slug)`. Fechar o navegador não interrompe nada.

O que foi mantido igual ao Streamlit (inventário 4.2 e 6.4):
- login de cada fornecedor com credencial + a busca de TODOS dentro de UMA
  operação `scraper.no_navegador` (a thread dona dos navegadores, com fila —
  quem chega depois vê "Aguardando a busca de outro operador terminar…");
- modo PARALELO (uma thread por fornecedor, só HTTP) quando há mais de uma
  sessão e todas têm `_http_cookie`; senão SEQUENCIAL, na thread dona;
- falha de um fornecedor inteiro não derruba o outro (`_registrar_falha_grave`);
- busca incremental (`indices`): o scraper recebe só o sub-lote e os índices
  voltam remapeados para a posição original antes de mesclar.
Não foram trazidos: os controles [dev] (diagnóstico XLSX, limpar cache).

CANCELAMENTO (novo). Usa o mecanismo de interrupção que o scraper já tem: o
aviso de progresso levanta `scraper.OperacaoInterrompida` (BaseException — não
é engolida pelos `except Exception` do scraper), o `no_navegador` marca a
operação como interrompida e ela aborta. Duas coisas a mais, para o cancelar
valer de verdade sem editar o scraper:
- o scraper recebe CÓPIAS dos itens (`_ItemDoLote`) que levantam a mesma
  interrupção quando o cancelamento foi pedido. Sem isso, o pool interno do
  `buscar_precos_para_itens` só devolveria o controle depois de consultar o
  lote inteiro (o `with ThreadPoolExecutor` espera as tarefas já enfileiradas)
  — horas gastando o limite de consultas dos sites à toa;
- no modo paralelo a thread dona ESPERA os fornecedores pararem antes de
  liberar a fila: eles deixam a sessão em modo "só HTTP" enquanto vivem, e uma
  busca nova não pode começar com esse modo sendo desligado por baixo dela.
Cancelada, a tarefa não grava NADA no rascunho; o que já foi consultado fica
no cache de preços do backend (2 dias), então refazer é rápido.

REINÍCIO DO SERVIÇO (2026-11-15). As tarefas vivem na memória e um lote leva
horas: uma atualização do sistema no meio matava a busca e o operador, ao
voltar, achava o pregão parado. Enquanto a busca roda fica uma MARCA em disco
(`data/rascunhos/<slug>.busca`, ao lado do rascunho — o rascunho em si não
muda); ao subir, o serviço retoma as buscas marcadas
(`retomar_buscas_interrompidas`). O que já tinha sido consultado responde do
cache, então a retomada só gasta consulta com o que faltava. A marca sai
quando a tarefa termina de qualquer jeito (pronta, cancelada ou com erro) e
uma busca é retomada no máximo `_MAX_RETOMADAS` vezes — se é ela que derruba
o serviço, não fica em laço.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import queue
import threading
import time
from typing import Optional

from pathlib import Path

from pregoes import credenciais, erros, rascunho, scraper
from pregoes.extrator import ItemExtraido
from pregoes.web import regras_selecao as regras
from pregoes.web.pregao import Pregao, fornecedores_configurados, trava
from pregoes.web import tarefas
from pregoes.web.tarefas import Tarefa

_log = logging.getLogger("pregoes.web")

# app.py L1672 (`_MSG_PAUSA_LIMITE`), sem o "não feche esta tela": aqui a
# busca roda no servidor e a página pode ser fechada.
MSG_PAUSA_LIMITE = ("O site dos fornecedores limitou as consultas. A busca "
                    "pausou e continua sozinha em alguns minutos.")
MSG_AGUARDANDO = "Aguardando a busca de outro operador terminar…"
MSG_ITENS_MUDARAM = ("A lista de itens deste pregão mudou enquanto a busca rodava. Os "
                     "resultados foram descartados para não ligar preço ao item errado "
                     "— inicie a busca de novo (o que já foi consultado responde da "
                     "memória).")


class _ItemDoLote(ItemExtraido):
    """Cópia de um item entregue ao scraper. Igual ao original, mas a leitura
    da descrição (a 1ª coisa que o scraper faz com cada item) interrompe o
    lote quando o cancelamento foi pedido — ver o docstring do módulo."""

    def __getattribute__(self, nome):
        if nome == "descricao" and object.__getattribute__(self, "_tarefa").cancelamento_pedido:
            raise scraper.OperacaoInterrompida()
        return object.__getattribute__(self, nome)


def _copia_cancelavel(item: ItemExtraido, tarefa: Tarefa) -> _ItemDoLote:
    copia = _ItemDoLote(**{c.name: getattr(item, c.name) for c in dataclasses.fields(ItemExtraido)})
    object.__setattr__(copia, "_tarefa", tarefa)
    return copia


def _tempo(segundos: float) -> str:
    """Decorrido "MM:SS"; de 1 hora em diante "{h}h {mm}min" (app.py L1830)."""
    m, s = divmod(int(segundos), 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h:d}h {m:02d}min"
    return f"{m:02d}:{s:02d}"


def _extras_dos_stats(stats: list) -> dict:
    """O placar por fornecedor concluído — (nome, ok, variação, vazio) — como
    a tarefa publica: a lista crua e um texto pronto por fornecedor."""
    extra: dict = {"stats": [list(s) for s in stats]}
    for nome, ok, var, vazio in stats:
        extra[f"resumo_{nome}"] = (f"{ok} encontrados · {var} por variação · "
                                   f"{vazio} sem resultado")
    return extra


class _Lote:
    """Um lote em andamento: o que a thread dona acumula e como o progresso
    chega à tarefa."""

    def __init__(self, itens: list, alvo_indices: list[int], fornecedores: list[str],
                 tarefa: Tarefa):
        self.tarefa = tarefa
        self.fornecedores = fornecedores
        self.alvo_indices = alvo_indices
        self.itens_alvo = [_copia_cancelavel(itens[i], tarefa) for i in alvo_indices]
        self.total = len(alvo_indices)
        # Sempre pela posição ORIGINAL do item (o scraper devolve pela posição
        # no sub-lote; `_absorver` remapeia).
        self.resultados: dict[int, list] = {i: [] for i in alvo_indices}
        self.erros: list = []
        self.cache_hits = 0
        self.cache_misses = 0
        self.stats: list[tuple[str, int, int, int]] = []   # (nome, ok, variação, vazio)
        self.avisos_memoria: list[str] = []   # fornecedor sem login, respondido do cache
        self.sem_login: set[str] = set()      # login recusado pela proteção contra robôs

    # --- progresso: roda na thread da TAREFA (o no_navegador devolve) --------
    def progresso(self, frac: float, detalhe: str, feitos: int, total: int,
                  por_fornecedor: Optional[dict] = None, stats: Optional[list] = None,
                  rotulo: Optional[str] = None) -> None:
        if self.tarefa.cancelamento_pedido:
            raise scraper.OperacaoInterrompida()
        extra = {"feitos": feitos, "total": total,
                 "rotulo": rotulo or ("Aguardando início" if feitos <= 0
                                      else f"Item {feitos} de {total}")}
        if por_fornecedor:
            extra["por_fornecedor"] = por_fornecedor
            # Textos prontos para a página (`data-extra` só troca texto).
            for nome, (a, t) in por_fornecedor.items():
                extra[f"prog_{nome}"] = f"{a} de {t}"
        extra.update(_extras_dos_stats(stats or []))
        self.tarefa.atualizar(frac, detalhe, **extra)

    def aguardando(self) -> None:
        self.tarefa.atualizar(0.0, MSG_AGUARDANDO, feitos=0, total=self.total,
                              rotulo="Aguardando início")

    # --- acumuladores (thread dona) ------------------------------------------
    def _absorver(self, nome: str, lote) -> None:
        """Sumário + mesclagem de um `ResultadoLote` (app.py `_absorver_lote`,
        L1890): ok exclui os por variação; posição no sub-lote → índice
        original, também nos erros."""
        n_ok = sum(1 for bag in lote.resultados.values() if bag)
        n_var = sum(1 for bag in lote.resultados.values()
                    if bag and any(r.confianca == "variacao" for r in bag))
        self.stats.append((nome, n_ok - n_var, n_var, self.total - n_ok))
        for sub_idx, bag in lote.resultados.items():
            self.resultados[self.alvo_indices[sub_idx]].extend(bag)
        for e in lote.erros:
            if 0 <= e.indice_item < len(self.alvo_indices):
                e = dataclasses.replace(e, indice_item=self.alvo_indices[e.indice_item])
            self.erros.append(e)
        self.cache_hits += lote.cache_hits
        self.cache_misses += lote.cache_misses

    def _registrar_falha_grave(self, nome: str, exc: Exception) -> None:
        """Falha do fornecedor inteiro (login/layout): descarta a sessão do
        cache (a próxima busca reloga) e registra o erro global (app.py
        L1911). O outro fornecedor segue."""
        _log.error("falha grave na busca em %s", nome, exc_info=exc)
        try:
            scraper.fechar_sessao_viva(nome)
        except Exception:
            pass
        self.erros.append(scraper.ErroBusca(
            indice_item=-1, fornecedor=nome, descricao_resumo="(login/inicialização)",
            mensagem=erros.mensagem_amigavel(exc, f"buscar na {nome.capitalize()}")))
        self.stats.append((nome, 0, 0, self.total))

    def _sem_login_responde_da_memoria(self, nome: str, exc: Exception) -> None:
        """O login no fornecedor falhou: em vez de devolver NADA, responde com
        o que as buscas dos últimos 2 dias deixaram guardado (Q22 — em
        18/11/2026 havia 320 de 354 itens de um pregão na memória e a busca
        voltava vazia). O erro do login continua registrado, com a contagem."""
        _log.error("falha grave na busca em %s", nome, exc_info=exc)
        try:
            scraper.fechar_sessao_viva(nome)
        except Exception:
            pass
        try:
            lote = scraper.resultados_da_memoria(self.itens_alvo, nome)
        except Exception:      # memória ilegível não pode esconder o erro do login
            _log.exception("não consegui ler a memória de preços de %s", nome)
            lote = scraper.ResultadoLote(resultados={})
        achados = sum(1 for bag in lote.resultados.values() if bag)
        mensagem = erros.mensagem_amigavel(exc, f"buscar na {nome.capitalize()}")
        if achados:
            mensagem += (f" Usei os preços guardados das buscas dos últimos 2 dias: "
                         f"{achados} de {self.total} itens.")
        self.erros.append(scraper.ErroBusca(
            indice_item=-1, fornecedor=nome, descricao_resumo="(login/inicialização)",
            mensagem=mensagem))
        recusado = scraper._MARCA_LOGIN_RECUSADO in str(exc)
        if recusado:
            self.sem_login.add(nome)
        if recusado and not achados:
            # No lugar do aviso genérico "site instável, aguarde alguns
            # minutos": esperar não resolve, e o aviso fazia os operadores
            # repetirem a busca (~20 vezes entre 17 e 23/11 — Q22).
            self.avisos_memoria.append(
                f"<b>Atenção — {nome.capitalize()}:</b> o site não deixou o sistema "
                "entrar (proteção contra robôs). Esta busca ficou <b>sem nenhum preço "
                f"da {nome.capitalize()}</b>. Tentar de novo agora não resolve — o "
                "acesso depende do fornecedor liberar (avise o suporte).")
        if achados:
            self.avisos_memoria.append(
                f"<b>Atenção — {nome.capitalize()}:</b> o site não deixou o sistema "
                f"entrar. Os preços de <b>{achados} de {self.total} itens</b> vieram das "
                "buscas dos últimos 2 dias — não foram consultados agora. Os demais "
                "ficaram sem preço deste fornecedor.")
        self._absorver(nome, lote)
        _log.info("%s sem login: %d de %d itens respondidos da memória de preços",
                  nome, achados, self.total)

    # --- a operação inteira: roda na thread DONA dos navegadores --------------
    def buscar_na_thread_dona(self, progresso) -> dict:
        n_forn = len(self.fornecedores)
        sessoes: dict = {}
        for forn_idx, nome in enumerate(self.fornecedores):
            if not credenciais.fornecedor_configurado(nome):
                continue
            pela_api = credenciais.carregar_api(nome) is not None
            progresso(frac=forn_idx / max(n_forn, 1) * 0.05,
                      detalhe=(f"Preparando o catálogo da {nome.capitalize()}…" if pela_api
                               else f"Fazendo login em {nome.capitalize()}…"),
                      feitos=0, total=self.total, stats=list(self.stats))
            try:
                sessoes[nome] = scraper.obter_sessao_viva(nome)
            except Exception as exc:
                self._sem_login_responde_da_memoria(nome, exc)

        paralelo = (len(sessoes) > 1
                    and all(getattr(f, "_http_cookie", None) for f in sessoes.values()))
        if paralelo:
            self._buscar_em_paralelo(sessoes, progresso)
        else:
            self._buscar_em_sequencia(sessoes, progresso)
        return regras.avisos_pagamento_de(sessoes)

    def _buscar_em_sequencia(self, sessoes: dict, progresso) -> None:
        """Um fornecedor por vez, na thread dona (app.py L1983-2008)."""
        n_forn = len(self.fornecedores)
        prog: dict = {}
        for forn_idx, nome in enumerate(self.fornecedores):
            forn = sessoes.get(nome)
            if forn is None:
                continue      # sem credencial, ou o login já falhou (registrado)

            def cb(atual, total, msg, _forn_idx=forn_idx, _nome=nome):
                prog[_nome] = (atual, total)
                progresso(frac=(_forn_idx + atual / max(total, 1)) / max(n_forn, 1),
                          detalhe=f"{_nome.capitalize()} · fornecedor {_forn_idx + 1} "
                                  f"de {n_forn} — {msg}",
                          feitos=atual, total=total, por_fornecedor=dict(prog),
                          stats=list(self.stats))

            try:
                lote = scraper.buscar_precos_para_itens(
                    self.itens_alvo, [forn], progresso_callback=cb)
            except Exception as exc:
                self._registrar_falha_grave(nome, exc)
                continue
            self._absorver(nome, lote)

    def _buscar_em_paralelo(self, sessoes: dict, progresso) -> None:
        """Uma thread por fornecedor, só HTTP — os workers nunca tocam o
        navegador (app.py `_buscar_fornecedores_paralelo`, L1679, e o trecho
        L1959-1982). Os workers só enfileiram; quem avisa o progresso é esta
        thread (a dona)."""
        fila: "queue.Queue" = queue.Queue()
        saida: dict = {}
        tarefa = self.tarefa

        def _avisar(nome, atual, total, msg) -> None:
            if tarefa.cancelamento_pedido:      # para ESTE fornecedor já
                raise scraper.OperacaoInterrompida()
            fila.put((nome, atual, total, msg))

        def _worker(nome: str, forn) -> None:
            try:
                forn._http_only = True
                saida[nome] = scraper.buscar_precos_para_itens(
                    self.itens_alvo, [forn],
                    progresso_callback=lambda a, t, m, _n=nome: _avisar(_n, a, t, m))
            except scraper.OperacaoInterrompida:
                pass                             # cancelada: sem resultado
            except Exception as exc:   # noqa: BLE001 — worker nunca propaga cru
                saida[nome] = exc
            finally:
                forn._http_only = False
                fila.put((nome, None, None, None))   # sinal de término

        prog = {n: (0, self.total) for n in sessoes}

        def _pintar(detalhe: str) -> None:
            frac = sum(a / max(t, 1) for a, t in prog.values()) / max(len(prog), 1)
            progresso(frac=frac, detalhe=detalhe,
                      feitos=sum(a for a, _ in prog.values()),
                      total=sum(t for _, t in prog.values()),
                      por_fornecedor=dict(prog), stats=list(self.stats))

        def _placar() -> str:
            return " · ".join(f"{n.capitalize()} {a}/{t}" for n, (a, t) in prog.items())

        threads = [threading.Thread(target=_worker, args=(n, f), daemon=True,
                                    name=f"busca-{n}")
                   for n, f in sessoes.items()]
        for t in threads:
            t.start()
        try:
            vivos, calado_s, ultimo = len(threads), 0, _placar()
            while vivos:
                try:
                    nome, atual, total, msg = fila.get(timeout=1)
                except queue.Empty:
                    # Sem item novo. De segundo em segundo repete o último
                    # aviso (é assim que o cancelamento é percebido rápido); a
                    # cada 5 s, se o site limitou as consultas, diz que o lote
                    # está em pausa em vez de parecer travado.
                    calado_s += 1
                    em_pausa = calado_s % 5 == 0 and scraper.pausa_por_limite() > 0
                    _pintar(MSG_PAUSA_LIMITE if em_pausa else ultimo)
                    continue
                calado_s = 0
                if atual is None:
                    vivos -= 1
                    continue
                prog[nome] = (atual, total)
                ultimo = f"{_placar()} — {msg}" if msg else _placar()
                _pintar(ultimo)
        finally:
            # Também na interrupção: ninguém usa as sessões enquanto um worker
            # ainda pode desligar o modo "só HTTP" delas.
            for t in threads:
                t.join()
        if tarefa.cancelamento_pedido:
            # Os workers pararam por causa do cancelamento, não por falha: sem
            # isto o laço abaixo os trataria como "fornecedor sem resultado" e
            # derrubaria as sessões logadas.
            raise scraper.OperacaoInterrompida()
        for nome in sessoes:
            r = saida.get(nome)
            if r is None or isinstance(r, Exception):
                self._registrar_falha_grave(
                    nome, r if isinstance(r, Exception)
                    else RuntimeError("fornecedor terminou sem resultado"))
            else:
                self._absorver(nome, r)


# --------------------------------------------------------------------------
# Início da tarefa e retomada depois de um reinício do serviço
# --------------------------------------------------------------------------

_MAX_RETOMADAS = 2


def _marca(slug: str) -> Path:
    return Path(rascunho.DIR) / f"{slug}.busca"


def _ler_marca(caminho: Path) -> Optional[dict]:
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dados if isinstance(dados, dict) else None


def iniciar_busca(pregao: Pregao, indices: Optional[list[int]],
                  retomadas: int = 0) -> Tarefa:
    """Dispara a busca de preços do pregão como tarefa do servidor, deixando
    a marca que permite retomá-la se o serviço reiniciar no meio."""
    slug = pregao.slug

    def _corpo(tarefa: Tarefa):
        marca = _marca(slug)
        try:
            marca.write_text(json.dumps({"indices": indices, "retomadas": retomadas}),
                             encoding="utf-8")
        except OSError:
            _log.warning("não consegui gravar a marca de busca de %s", slug)
        try:
            return executar_busca(slug, indices, tarefa)
        finally:
            marca.unlink(missing_ok=True)

    return tarefas.iniciar("busca", slug, f"Buscando preços — {pregao.titulo}", _corpo)


def retomar_buscas_interrompidas() -> int:
    """Ao subir: recomeça as buscas que o reinício do serviço interrompeu
    (ver o docstring do módulo). Devolve quantas retomou."""
    retomadas = 0
    for caminho in sorted(Path(rascunho.DIR).glob("*.busca")):
        dados = _ler_marca(caminho)
        slug = caminho.stem
        pregao = Pregao.abrir(slug)
        vezes = int((dados or {}).get("retomadas") or 0)
        if dados is None or pregao is None or vezes >= _MAX_RETOMADAS:
            if pregao is not None and dados is not None:
                _log.warning("busca do pregão %s não foi retomada de novo (já foi %d "
                             "vezes) — inicie pela tela", slug, vezes)
            caminho.unlink(missing_ok=True)
            continue
        indices = dados.get("indices")
        if not (indices is None or isinstance(indices, list)):
            caminho.unlink(missing_ok=True)
            continue
        _log.info("retomando a busca de preços do pregão %s, interrompida pelo "
                  "reinício do serviço", slug)
        iniciar_busca(pregao, indices, retomadas=vezes + 1)
        retomadas += 1
    return retomadas


def executar_busca(slug: str, indices: Optional[list[int]], tarefa: Tarefa) -> Optional[dict]:
    """Tarefa "busca": busca os preços dos itens do pregão `slug` e grava no
    rascunho. `indices=None` = busca completa (substitui os resultados);
    lista = incremental (só esses itens; mescla, mantendo as escolhas).

    Devolve `{"tipo": "ok"|"alerta", "texto": …}` para a tela mostrar ao
    terminar, ou None quando foi cancelada / o pregão sumiu."""
    pregao = Pregao.abrir(slug)
    if pregao is None:
        raise RuntimeError("pregão não encontrado")
    itens = list(pregao.itens_revisados)
    fornecedores = fornecedores_configurados()
    if indices is None:
        alvo_indices = list(range(len(itens)))
    else:
        alvo_indices = sorted({i for i in indices if 0 <= i < len(itens)})
    if not alvo_indices or not fornecedores:
        return None

    inicio = time.monotonic()
    bloqueios_antes = scraper.bloqueios_por_limite()
    lote = _Lote(itens, alvo_indices, fornecedores, tarefa)
    tarefa.atualizar(0.0, "Preparando ambiente…", feitos=0, total=lote.total,
                     rotulo="Aguardando início")
    try:
        avisos_pagamento = scraper.no_navegador(
            lote.buscar_na_thread_dona, progresso=lote.progresso,
            aguardando=lote.aguardando)
    except scraper.OperacaoInterrompida:
        avisos_pagamento = None
    if avisos_pagamento is None or tarefa.cancelamento_pedido:
        _log.info("LOTE cancelado: pregão %s — %d itens, depois de %s (nada gravado; "
                  "o que foi consultado fica no cache de preços)",
                  slug, lote.total, _tempo(time.monotonic() - inicio))
        return None

    with trava(slug):
        pregao = Pregao.abrir(slug)
        if pregao is None:              # descartado enquanto buscava
            return None
        if list(pregao.itens_revisados) != itens:
            # A revisão foi alterada no meio: as posições não valem mais.
            _log.warning("LOTE descartado: os itens do pregão %s mudaram durante a busca", slug)
            return {"tipo": "alerta", "texto": MSG_ITENS_MUDARAM}
        estado = pregao.estado
        if indices is None:
            estado["resultados_busca"] = lote.resultados
            regras.selecoes_default(itens, lote.resultados, pregao.selecoes,
                                    pregao.itens_nao_usar)
        else:
            regras.mesclar(itens, alvo_indices, lote.resultados,
                           estado.setdefault("resultados_busca", {}),
                           pregao.selecoes, pregao.itens_nao_usar)
        estado["erros_busca"] = lote.erros
        estado["avisos_pagamento"] = avisos_pagamento
        # Fornecedor sem login já tem o aviso dele (avisos_memoria): o de "site
        # instável" diria para esperar, o que não resolve.
        stats_com_login = [st for st in lote.stats if st[0] not in lote.sem_login]
        estado["avisos_lote_vazio"] = (regras.avisos_lote_vazio(stats_com_login, lote.total)
                                       + regras.avisos_recusa(lote.erros)
                                       + lote.avisos_memoria)
        pregao.salvar()

    tarefa.atualizar(1.0, "", feitos=lote.total, total=lote.total, rotulo="Busca concluída",
                     **_extras_dos_stats(lote.stats))
    # Uma linha por lote no log (app.py L2046): sem ela, só dava para saber
    # como a busca foi abrindo o rascunho do pregão.
    _log.info(
        "LOTE: %d itens em %s | com candidato %d | erros %d | por fornecedor "
        "(ok, variação, vazio) %s | ritmo %s, %d pausa(s) por limite",
        lote.total, _tempo(time.monotonic() - inicio),
        sum(1 for v in lote.resultados.values() if v), len(lote.erros),
        {n: (a, b, c) for n, a, b, c in lote.stats},
        scraper.ritmo_da_busca(), scraper.bloqueios_por_limite() - bloqueios_antes)
    return {"tipo": "ok",
            "texto": regras.resumo_do_lote(len(lote.resultados), lote.cache_hits,
                                           lote.cache_misses, len(lote.erros))}
