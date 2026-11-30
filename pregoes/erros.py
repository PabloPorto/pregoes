"""
Tradução de exceções técnicas em mensagens acionáveis para o operador leigo
(P0.4).

O operador não deve ver "RuntimeError: cookies de sessão não estabelecidos"
nem stacktraces de Playwright/Gemini. `mensagem_amigavel` mapeia os erros
comuns para um português claro com o que fazer. O detalhe técnico vai para o
log (data/pregoes.log), não para a tela.
"""
from __future__ import annotations

_RODAPE_LOG = " (O detalhe técnico foi salvo em data/pregoes.log.)"


def mensagem_amigavel(exc: Exception, contexto: str = "") -> str:
    """Devolve uma mensagem clara em PT-BR para a exceção dada.

    `contexto` é uma ação curta para o fallback genérico (ex: "buscar preços",
    "ler o PDF"). As regras vão da mais específica para a mais genérica.
    """
    texto = str(exc).lower()
    tipo = type(exc).__name__.lower()

    # API de Integração dos fornecedores (Q23): o texto do ErroAPI já é para
    # gente (o que houve e o que fazer). Vem antes das regras do Gemini, que
    # olham "api key"/"429".
    if tipo == "erroapi":
        return (f"Não consegui usar a API do fornecedor: {exc}." + _RODAPE_LOG)

    # Quota / billing do Gemini
    if ("resource_exhausted" in texto or "429" in texto
            or "quota" in texto or "billing" in texto):
        return ("A IA (Gemini) atingiu o limite de uso do dia. A extração e a "
                "padronização por IA ficam indisponíveis até o limite renovar "
                "— o sistema continua funcionando com a busca normal." + _RODAPE_LOG)

    # Chave Gemini inválida
    if "api key" in texto or "api_key" in texto or "permission denied" in texto:
        return ("A chave da IA (Gemini) parece inválida. Verifique em "
                "Configurações → IA." + _RODAPE_LOG)

    # Site do fornecedor RECUSOU o acesso (403/503). Vem antes da regra de
    # login porque o operador não deve sair conferindo e-mail e senha: a
    # credencial está certa, quem barrou foi o site. Sem esta regra a
    # mensagem cairia no fallback genérico ("algo deu errado").
    if "recusou o acesso" in texto:
        forn = ""
        if "almeida" in texto:
            forn = " da Almeida"
        elif "dantas" in texto:
            forn = " da Dantas"
        return (f"O site{forn} recusou o acesso agora — não é problema de "
                "e-mail ou senha. Costuma ser bloqueio temporário por excesso "
                "de acessos ou instabilidade do site. Espere alguns minutos e "
                "tente de novo." + _RODAPE_LOG)

    # Login recusado pela proteção contra robôs do site (reCAPTCHA) — vem
    # ANTES da regra de login: aqui o operador NÃO deve ir trocar a senha.
    if "proteção contra robôs" in texto:
        forn = ""
        if "almeida" in texto:
            forn = " da Almeida"
        elif "dantas" in texto:
            forn = " da Dantas"
        return (f"O site{forn} recusou a entrada do sistema pela proteção "
                "contra robôs — não é problema de e-mail ou senha, não precisa "
                "mexer em Configurações. Avise o suporte; enquanto isso a busca "
                "de preços neste fornecedor fica indisponível." + _RODAPE_LOG)

    # Login no fornecedor
    if ("cookies de sessão" in texto or "falha no login" in texto
            or "login" in texto):
        forn = ""
        if "almeida" in texto:
            forn = " da Almeida"
        elif "dantas" in texto:
            forn = " da Dantas"
        return (f"Não consegui entrar no site{forn}. Confira o e-mail e a senha "
                "em Configurações. Se estiverem certos, o site pode estar "
                "instável — tente de novo em alguns minutos." + _RODAPE_LOG)

    # Sem internet / rede
    if any(k in texto for k in (
            "getaddrinfo", "name or service not known", "err_internet",
            "net::", "connection refused", "connection error",
            "failed to establish", "max retries", "nameresolutionerror",
            "temporary failure in name resolution")):
        return ("Parece que está sem internet. Verifique a conexão e tente de "
                "novo." + _RODAPE_LOG)

    # Timeout (site lento, Playwright, etc.)
    if "timeout" in tipo or "timed out" in texto or "timeout" in texto:
        return ("A operação demorou demais — o site do fornecedor pode estar "
                "lento agora. Tente de novo em alguns minutos." + _RODAPE_LOG)

    # Fallback genérico
    acao = f" ao {contexto}" if contexto else ""
    return (f"Algo deu errado{acao}. Tente de novo; se persistir, envie o "
            "arquivo data/pregoes.log para o suporte." + _RODAPE_LOG)
