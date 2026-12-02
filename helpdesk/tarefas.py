"""Tarefas em segundo plano do serviço (só quando roda pelo app.py, nunca nos testes): encerrar resolvidos vencidos,
alertas de SLA/inventário, limpeza da fila de eventos do painel ao vivo e, na fase 07, o envio da fila de notificações
(thread própria, a cada poucos segundos), o resumo diário do TI e a leitura da caixa de e-mail. Uma thread, uma rodada
por minuto; cada
tarefa tem a própria trava no banco (tarefas_execucao), então produção e teste com bancos diferentes rodam cada uma a
sua, e duas instâncias no mesmo banco não repetem e-mail."""
import logging
import threading
import time

from .db import travar
from .db.repositorios import console as repo_console
from .servicos import alertas, portal

log = logging.getLogger(__name__)
INTERVALO_S = 60


def rodar(app):
    e = app.extensions['helpdesk']
    with e.banco.conexao() as conn:
        portal.fechar_vencidos(conn, e.config.fechar_resolvido_dias)
    with e.banco.conexao() as conn:
        msgs = alertas.verificar(conn, e.correio)
    e.correio.enviar(msgs)
    with e.banco.conexao() as conn:
        travar(conn)
        if repo_console.reservar_tarefa(conn, 'limpar_eventos', 24 * 60):
            repo_console.limpar_eventos(conn)
    rodar_backup_e_limpeza(e)
    rodar_retencao(e)
    rodar_agente(e)
    rodar_notificacoes_diarias(e)
    rodar_entrada_email(e)


def rodar_notificacoes_diarias(e, quando=None):
    """Fase 07: resumo diário do TI (no horário RESUMO_HORA, uma vez por dia) e limpeza da fila/sino."""
    from datetime import datetime

    from .servicos import central
    agora_local = quando or datetime.now().astimezone()
    msgs = []
    with e.banco.conexao() as conn:
        travar(conn)
        if repo_console.reservar_tarefa(conn, 'notificacoes_limpar', 24 * 60):
            central.limpar(conn)
        if agora_local.strftime('%H:%M') >= e.config.resumo_hora and _primeira_vez_hoje(conn, 'resumo_diario',
                                                                                         agora_local):
            msgs = central.resumo_diario(conn, e.correio, agora_local)
    e.correio.enviar(msgs)


def _primeira_vez_hoje(conn, nome, agora_local):
    """True (e marca) se a tarefa ainda não rodou hoje (dia local). Chamar com a trava de escrita."""
    from .datas import agora, ler_data
    r = conn.execute('SELECT ultima FROM tarefas_execucao WHERE nome = ?', (nome,)).fetchone()
    ultima = ler_data(r[0]) if r else None
    if ultima and ultima.astimezone(agora_local.tzinfo).date() >= agora_local.date():
        return False
    conn.execute('INSERT INTO tarefas_execucao (nome, ultima) VALUES (?, ?) '
                 'ON CONFLICT (nome) DO UPDATE SET ultima = excluded.ultima', (nome, agora()))
    return True


def rodar_entrada_email(e):
    """Fase 07: lê a caixa dedicada (respostas por e-mail e abertura por e-mail). Só com EMAIL_ENTRADA_MODO ligado."""
    if e.config.email_entrada_modo == 'desligado':
        return
    from .servicos import entrada_email
    with e.banco.conexao() as conn:
        travar(conn)
        if not repo_console.reservar_tarefa(conn, 'entrada_email', 2):
            return
    entrada_email.ler_caixa(e)


ENVIO_INTERVALO_S = 5


def laco_envio(app, parar=None):
    """Fase 07: envia a fila de notificações. Acorda quando chega mensagem nova (correio.acordar) ou a cada
    ENVIO_INTERVALO_S (mensagens que esperavam o agrupamento, o silêncio ou a retentativa)."""
    from .servicos import central
    e = app.extensions['helpdesk']
    while not (parar and parar.is_set()):
        e.correio.acordar.wait(ENVIO_INTERVALO_S)
        e.correio.acordar.clear()
        try:
            while central.processar(e) >= 50:  # lote cheio: continua sem esperar
                pass
        except Exception:
            log.exception('Envio de notificações falhou')


def rodar_agente(e):
    """Fase 05: limpa nonces vencidos (anti-replay) e abre "Sem contato" de máquinas caladas há dias. Fase 06:
    expira ações remotas que a máquina não pegou a tempo ou não respondeu."""
    from .db.repositorios import agente as repo_agente
    from .servicos import agente
    with e.banco.conexao() as conn:
        travar(conn)
        if repo_console.reservar_tarefa(conn, 'agente_nonces', 10):
            repo_agente.limpar_nonces(conn, agente.NONCE_MIN)
        if repo_console.reservar_tarefa(conn, 'agente_offline', 60):
            agente.verificar_offline(conn)
        if repo_console.reservar_tarefa(conn, 'acoes_expirar', 1):  # fase 06: fila de ações remotas
            from .servicos import acoes
            acoes.expirar(conn)


def rodar_retencao(e):
    """Fase 04 (LGPD): uma vez por dia, anonimiza os chamados encerrados há mais de N meses (0 = desligado)."""
    from .servicos import configuracoes, privacidade
    with e.banco.conexao() as conn:
        travar(conn)
        if repo_console.reservar_tarefa(conn, 'lgpd_retencao', 24 * 60):
            n = privacidade.aplicar_retencao(conn, configuracoes.obter(conn, 'retencao')['meses'])
            if n:
                log.info('Retenção LGPD: %s chamado(s) anonimizado(s).', n)


def rodar_backup_e_limpeza(e):
    """Fase 04: backup diário (01:30, uma vez por dia) e limpeza de sessões/bloqueios antigos (1x por dia)."""
    from .servicos import backup, bloqueio, sessoes
    backup.tarefa_diaria(e.config, e.banco)
    with e.banco.conexao() as conn:
        travar(conn)
        if repo_console.reservar_tarefa(conn, 'limpar_sessoes', 24 * 60):
            sessoes.limpar(conn)
            bloqueio.limpar(conn)


def iniciar(app):
    def laco():
        time.sleep(5)  # deixa o servidor subir primeiro
        while True:
            try:
                rodar(app)
            except Exception:  # uma rodada ruim não derruba as próximas
                log.exception('Tarefa em segundo plano falhou')
            time.sleep(INTERVALO_S)

    threading.Thread(target=laco, name='helpdesk-tarefas', daemon=True).start()
    threading.Thread(target=laco_envio, args=(app,), name='helpdesk-notificacoes', daemon=True).start()
