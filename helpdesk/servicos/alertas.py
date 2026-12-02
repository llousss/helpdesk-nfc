"""Alertas internos do TI, sem spam: cada chamado avisa UMA vez por estágio ("resposta em risco", "resolução
estourada"...). O painel mostra os mesmos números ao vivo (fila: KPIs e a visão Atrasados).

Fase 07: alerta IMEDIATO (e-mail urgente para o TI, EMAIL_ADMIN, sem horário de silêncio) só para prazo estourado ou
chamado de prioridade Crítica. "Em risco" de prioridade não crítica vai só para o sino do TI (e aparece no resumo
diário). Preventivas vencendo e estoque baixo (inventário) continuam no e-mail do TI, sem urgência.

Roda pela tarefa em segundo plano (helpdesk/tarefas.py) com trava no banco: duas instâncias com o mesmo banco não
mandam o e-mail duas vezes; em teste, EMAIL_MODO=log nunca envia.
"""
import logging

from ..db import travar
from ..db.repositorios import console as repo_console
from ..db.repositorios import fila as repo_fila
from . import atendimento, sla
from .portal import titulo

log = logging.getLogger(__name__)
INTERVALO_MIN = 5
NOMES = {'resposta': 'primeira resposta', 'resolucao': 'resolução'}


def novos_estagios(c):
    """Estágios de SLA que o chamado atingiu e ainda não foram avisados. -> (novos, todos)."""
    ja = set(filter(None, (c.get('sla_alertas') or '').split(',')))
    novos = []
    s = c.get('sla')
    if not s:
        return [], ja
    for tipo in ('resposta', 'resolucao'):
        estado = s[tipo]['estado']
        if estado in (sla.RISCO, sla.ESTOURADO):
            chave = f'{tipo}:{estado}'
            if chave not in ja:
                novos.append((tipo, estado))
                ja.add(chave)
    return novos, ja


def verificar(conn, correio, agora=None, forcar=False):
    """Uma rodada. -> mensagens de e-mail (no máximo uma) para enviar depois do commit."""
    travar(conn)
    if not forcar and not repo_console.reservar_tarefa(conn, 'alertas', INTERVALO_MIN):
        return []
    abertos = atendimento.anexar_sla(conn, repo_fila.listar(conn, {'visao': 'abertos'}), agora)
    linhas, so_sino = [], []
    for c in abertos:
        novos, todos = novos_estagios(c)
        if not novos:
            continue
        repo_console.marcar_alertas(conn, c['id'], todos)
        for tipo, estado in novos:
            p = c['sla'][tipo]
            quando = (f'atrasado {sla.texto_minutos(-p["restante"])}' if estado == sla.ESTOURADO
                      else f'faltam {sla.texto_minutos(p["restante"])} úteis')
            quem = c.get('resp_nome') or 'sem responsável'
            texto = (f'#{c["id"]} {titulo(c)} — {NOMES[tipo]} {quando} ({sla.NOMES_PRIORIDADE[c["prioridade"]]},'
                     f' {quem})')
            (linhas if estado == sla.ESTOURADO or c['prioridade'] == 'critica' else so_sino).append(texto)
    try:
        from . import inventario
        extras = inventario.alertas_pendentes(conn)
    except (ImportError, AttributeError):
        extras = []
    if so_sino:
        from . import central
        central.sino_equipe(conn, 'sla', f'{len(so_sino)} chamado(s) perto de estourar o prazo',
                            '; '.join(so_sino)[:300], '/admin?visao=atrasados')
    if not linhas and not extras:
        return []
    partes = []
    if linhas:
        partes.append('Chamados perto de estourar ou já fora do prazo (SLA):\n' + '\n'.join(f'- {x}' for x in linhas))
    if extras:
        partes.append('Inventário:\n' + '\n'.join(f'- {x}' for x in extras))
    assunto = 'HelpDesk: ' + ', '.join(filter(None, [
        f'{len(linhas)} alerta(s) de SLA' if linhas else '', f'{len(extras)} do inventário' if extras else '']))
    corpo = ('\n\n'.join(partes) + f'\n\nAbra a fila: {correio.url_painel}/admin?visao=atrasados\n'
             '\nVocê recebe cada alerta uma vez só (estes e-mails são agrupados a cada 5 minutos).')
    log.info('Alertas do TI: %d de SLA, %d do inventário', len(linhas), len(extras))
    from .notificacoes import Mensagem
    return [Mensagem(correio.admin, assunto, corpo, evento='sla', urgente=bool(linhas),
                     resumo=f'{len(linhas)} chamado(s) fora do prazo ou críticos' if linhas else assunto)]
