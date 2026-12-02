"""Regras do portal do colaborador e da conversa do chamado (fase 02). Sem Flask: testável sem HTTP.

Quem pode o quê (checado aqui, além do @exige da rota):
- dono (mesmo e-mail de quem abriu): vê tudo o que é público do chamado, conversa, anexa, reabre e avalia;
- quem deu +1: vê só o resumo e a linha do tempo (nada de quem abriu, da conversa nem dos anexos);
- nota interna e anexo interno: só o TI (o repositório de mensagens já filtra em `publicas=True`).

E-mails: as funções devolvem as mensagens; quem chama envia depois do commit (igual a servicos/chamados.py).
"""
import logging

from ..datas import ha
from ..db import travar
from ..db.repositorios import chamados as repo
from ..db.repositorios import conhecimento as repo_kb
from ..db.repositorios import mensagens as repo_msg
from ..db.repositorios import portal as repo_portal
from . import automacao
from . import chamados as svc
from . import notificacoes as notif
from .auditoria import SISTEMA, auditar

log = logging.getLogger(__name__)

PENDENTE, ANDAMENTO, AGUARDANDO, CONCLUIDO = svc.PENDENTE, svc.ANDAMENTO, svc.AGUARDANDO, svc.CONCLUIDO
TEXTO_MAX = 4000
CHAMADOS_HORA_CONTA = 8  # anti-abuso por conta (além do limite por IP da rota)


class Erro(Exception):
    """Pedido inválido: a mensagem vai para a tela."""


# ---------------------------------------------------------------- situação em linguagem simples

SITUACOES = {
    'voce': ('Precisamos de você', 'chat-dots-fill', 0),
    'confirme': ('Resolvido — confirme', 'check2-circle', 1),
    'atendendo': ('O TI está resolvendo', 'tools', 2),
    'fila': ('Aguardando o TI', 'hourglass-split', 3),
    'encerrado': ('Encerrado', 'archive', 4),
}


def chave_situacao(c):
    if c['status'] == AGUARDANDO:
        return 'voce'
    if c['status'] == CONCLUIDO:
        return 'encerrado' if c.get('fechado_em') else 'confirme'
    if c['status'] == ANDAMENTO:
        return 'atendendo'
    return 'fila'


def situacao(c):
    chave = chave_situacao(c)
    texto, icone, ordem = SITUACOES[chave]
    return {'chave': chave, 'texto': texto, 'icone': icone, 'ordem': ordem}


def tem_novidade(c):
    nov = c.get('novidade_em')
    return bool(nov) and (not c.get('visto_em') or nov > c['visto_em'])


def titulo(c):
    """Título curto: problema da etiqueta ou a primeira linha da descrição."""
    texto = c.get('problema') or (c.get('descricao') or '').strip().split('\n')[0]
    return texto if len(texto) <= 90 else texto[:87].rstrip() + '…'


def etapas(c):
    """Linha do tempo do topo: aberto -> em atendimento -> resolvido (-> encerrado)."""
    feito_ini = bool(c.get('data_inicio')) or c['status'] in (ANDAMENTO, AGUARDANDO, CONCLUIDO)
    lista = [
        {'rotulo': 'Aberto', 'quando': c['data_hora'], 'feito': True},
        {'rotulo': 'Em atendimento', 'quando': c.get('data_inicio'), 'feito': feito_ini},
        {'rotulo': 'Resolvido', 'quando': c.get('data_conclusao'), 'feito': c['status'] == CONCLUIDO},
    ]
    atual = 2 if c['status'] == CONCLUIDO else (1 if feito_ini else 0)
    for i, e in enumerate(lista):
        e['atual'] = i == atual
    return lista


def meus_chamados(conn, email):
    """Cartões do início: abertos primeiro (o que precisa da pessoa no topo), depois os encerrados."""
    lista = repo_portal.meus(conn, email)
    for c in lista:
        c['situacao'] = situacao(c)
        c['novidade'] = tem_novidade(c)
        c['titulo'] = titulo(c)
    # a lista vem do mais recente para o mais antigo; a ordenação estável mantém isso dentro de cada grupo
    ativos = sorted([c for c in lista if c['situacao']['chave'] != 'encerrado'],
                    key=lambda c: (c['situacao']['ordem'], not c['novidade']))
    encerrados = [c for c in lista if c['situacao']['chave'] == 'encerrado']
    return ativos, encerrados


def obter(conn, chamado_id, email):
    """Chamado visível para a pessoa (dono ou +1), ou None (inclui 'não existe' e 'é de outra pessoa')."""
    c = repo_portal.obter_para(conn, chamado_id, email)
    if c:
        c['situacao'] = situacao(c)
        c['titulo'] = titulo(c)
        c['etapas'] = etapas(c)
    return c


def conversa(conn, c):
    """Mensagens públicas (sem nota interna). Quem só deu +1 vê apenas os eventos (linha do tempo)."""
    msgs = repo_msg.do_chamado(conn, c['id'], publicas=True)
    if c['papel'] != 'dono':
        msgs = [m for m in msgs if m['tipo'] == 'evento']
        for m in msgs:
            m['anexos'] = []
            m['texto'] = m['texto'].split('\n')[0]  # sem a "Solução: ..." (é de quem abriu)
    return msgs


def anexos_de_abertura(conn, c):
    return repo_msg.anexos_de_abertura(conn, c['id']) if c['papel'] == 'dono' else []


def marcar_visto(conn, c, email):
    repo_portal.marcar_visto(conn, c['id'], email)


def estado(conn, c):
    """Para a atualização ao vivo da página: muda quando aparece novidade pública."""
    return {'status': c['status'], 'situacao': c['situacao']['chave'], 'novidade_em': c.get('novidade_em'),
            'mensagens': repo_msg.contagem_publica(conn, c['id']) if c['papel'] == 'dono' else None}


# ---------------------------------------------------------------- ações do colaborador

def _exigir_dono(c):
    if not c or c.get('papel') != 'dono':
        raise Erro('Só quem abriu o chamado pode fazer isso.')


def _texto(texto, obrigatorio=True, rotulo='a mensagem'):
    texto = (texto or '').strip()
    if obrigatorio and not texto:
        raise Erro(f'Escreva {rotulo}.')
    return texto[:TEXTO_MAX]


def limite_da_conta(conn, email):
    if repo_portal.abertos_hoje_por(conn, email, ha(minutos=60)) >= CHAMADOS_HORA_CONTA:
        raise Erro('Você abriu muitos chamados na última hora. Se for urgente, ligue para o TI.')


def gravar_anexos(conn, chamado_id, mensagem_id, salvos, interno=False):
    for s in salvos:
        repo_msg.anexar(conn, chamado_id, mensagem_id, s['arquivo'], s['tipo'], s['nome_original'], s['tamanho'],
                        interno)


def enviar_mensagem(conn, ator, correio, c, colaborador, texto, salvos=()):
    """Mensagem do dono. Se o TI esperava resposta ("Precisamos de você"), volta para atendimento."""
    _exigir_dono(c)
    if c.get('fechado_em'):
        raise Erro('Este chamado já foi encerrado. Se o problema voltou, abra um novo.')
    texto = _texto(texto, obrigatorio=not salvos) or '(anexo)'
    travar(conn)
    mid = repo_msg.inserir(conn, c['id'], 'colaborador', texto, colaborador['nome'], colaborador['email'])
    gravar_anexos(conn, c['id'], mid, salvos)
    repo_portal.marcar_resposta(conn, c['id'], 'colaborador')
    depois = {'mensagem': mid, 'anexos': len(salvos)}
    if c['status'] == AGUARDANDO:
        repo.atualizar_status(conn, c['id'], ANDAMENTO)
        svc.registrar_evento(conn, c['id'], 'Respondeu; voltou para atendimento.', colaborador['nome'],
                             colaborador['email'], novidade=False)
        depois['status'] = ANDAMENTO
    repo_portal.marcar_visto(conn, c['id'], colaborador['email'])
    auditar(conn, ator, 'chamado.mensagem', 'chamado', c['id'], {'status': c['status']} if 'status' in depois else None,
            depois)
    atual = repo.obter(conn, c['id'])
    return [notif.mensagem_para_ti(correio, atual, colaborador['nome'], texto)]


def reabrir(conn, ator, correio, c, colaborador, texto):
    """"Ainda não resolveu": volta para a fila do TI com o motivo na conversa."""
    _exigir_dono(c)
    if c['status'] != CONCLUIDO or c.get('fechado_em'):
        raise Erro('Só dá para reabrir um chamado resolvido que ainda não foi encerrado.')
    texto = _texto(texto, rotulo='o que ainda está acontecendo')
    travar(conn)
    repo_portal.reabrir(conn, c['id'])
    repo_msg.inserir(conn, c['id'], 'colaborador', texto, colaborador['nome'], colaborador['email'])
    svc.registrar_evento(conn, c['id'], 'Reaberto: ainda não resolveu.', colaborador['nome'], colaborador['email'],
                         novidade=False)
    repo_portal.marcar_resposta(conn, c['id'], 'colaborador')
    repo_portal.marcar_visto(conn, c['id'], colaborador['email'])
    auditar(conn, ator, 'chamado.reabrir', 'chamado', c['id'], {'status': CONCLUIDO},
            {'status': PENDENTE, 'motivo': texto})
    atual = repo.obter(conn, c['id'])
    return [notif.mensagem_para_ti(correio, atual, colaborador['nome'], texto, reabriu=True)]


def confirmar(conn, ator, c, colaborador, nota=None, comentario=None):
    """"Resolveu, obrigado": encerra o chamado e guarda a avaliação (1 a 5, opcional) e o comentário."""
    _exigir_dono(c)
    if c['status'] != CONCLUIDO or c.get('fechado_em'):
        raise Erro('Este chamado não está esperando confirmação.')
    if nota is not None and nota not in (1, 2, 3, 4, 5):
        raise Erro('A avaliação vai de 1 a 5 estrelas.')
    comentario = _texto(comentario, obrigatorio=False)[:1000] or None
    travar(conn)
    repo_portal.fechar(conn, c['id'])
    if nota or comentario:
        repo_portal.avaliar(conn, c['id'], nota, comentario)
    estrelas = f' (nota {nota})' if nota else ''
    svc.registrar_evento(conn, c['id'], f'Encerrado: {colaborador["nome"]} confirmou que resolveu{estrelas}.',
                         colaborador['nome'], colaborador['email'], novidade=False)
    if comentario:
        repo_msg.inserir(conn, c['id'], 'colaborador', comentario, colaborador['nome'], colaborador['email'])
    repo_portal.marcar_visto(conn, c['id'], colaborador['email'])
    auditar(conn, ator, 'chamado.avaliar', 'chamado', c['id'], None,
            {'fechado': True, 'avaliacao': nota, 'comentario': comentario})


def apoiar(conn, ator, correio, chamado_id, colaborador):
    """+1 de quem está logado (aviso de parecido no "Abrir chamado"). -> (situação, mensagens).
    situação: 'ok' | 'ja' | 'fechado' | 'proprio' | 'inexistente'."""
    travar(conn)
    c = repo.obter(conn, chamado_id)
    if not c:
        return 'inexistente', []
    email = colaborador['email'].lower()
    if (c['email'] or '').lower() == email:
        return 'proprio', []
    if c['status'] not in repo.ABERTOS:
        return 'fechado', []
    if any((p['email'] or '').lower() == email for p in c['mais_um']):
        return 'ja', []
    if not pode_apoiar(conn, c, colaborador):  # só o que apareceria como "parecido" (não dá para varrer ids)
        return 'inexistente', []
    repo.inserir_mais_um(conn, chamado_id, colaborador['nome'], email)
    automacao.avaliar(conn, chamado_id)
    repo_portal.marcar_visto(conn, chamado_id, email)
    auditar(conn, ator, 'chamado.apoiar', 'chamado', chamado_id, None, {'pessoas': len(c['mais_um']) + 2})
    c = repo.obter(conn, chamado_id)
    msgs = []
    if 1 + len(c['mais_um']) == notif.PESSOAS_ALERTA:
        msgs.append(notif.aviso_admin_prioridade(correio, c, None, notif.PESSOAS_ALERTA))
    return 'ok', msgs


def pode_apoiar(conn, c, colaborador):
    """Mesma regra do aviso de parecidos: chamado de equipamento (já é público na etiqueta) ou, sem equipamento,
    da mesma categoria aberto por alguém do mesmo setor nos últimos 2 dias."""
    if c['equipamento_codigo']:
        return True
    return any(p['id'] == c['id'] for p in repo_portal.parecidos(
        conn, None, c['categoria'], colaborador.get('setor'), ha(2), colaborador['email'], limite=50))


def fechar_vencidos(conn, dias):
    """Resolvido sem resposta há `dias` dias: encerra sozinho (sem e-mail). Idempotente. -> ids fechados."""
    if not dias:
        return []
    travar(conn)
    fechados = []
    for chamado_id in repo_portal.resolvidos_vencidos(conn, ha(dias)):
        if repo_portal.fechar(conn, chamado_id, automatico=True):
            svc.registrar_evento(conn, chamado_id, f'Encerrado automaticamente: sem resposta em {dias} dias.',
                                 'Sistema', 'sistema', novidade=False)
            auditar(conn, SISTEMA, 'chamado.fechar_auto', 'chamado', chamado_id, None, {'dias': dias})
            fechados.append(chamado_id)
    if fechados:
        log.info('Chamados encerrados automaticamente (%s dias sem resposta): %s', dias, fechados)
    return fechados


# ---------------------------------------------------------------- lado do TI

def conversa_ti(conn, chamado_id):
    """Tudo, inclusive notas internas e anexos internos (tela do TI)."""
    return repo_msg.do_chamado(conn, chamado_id, publicas=False)


def responder(conn, ator, correio, equipamento_de, chamado_id, texto, interna=False, salvos=(), status_depois=None):
    """Resposta ao colaborador ou nota interna (nunca sai do TI), com anexos e mudança de situação opcional.
    Concluir junto com uma resposta pública usa o texto como solução. -> mensagens de e-mail."""
    c = repo.obter(conn, chamado_id)
    if not c:
        raise Erro('Chamado não encontrado.')
    texto = _texto(texto, obrigatorio=not salvos) or '(anexo)'
    if status_depois and status_depois not in repo.STATUS:
        raise Erro('Situação inválida.')
    if interna and status_depois == AGUARDANDO:
        raise Erro('Para pedir uma resposta ao colaborador, escreva uma resposta (não uma nota interna).')
    travar(conn)
    mid = repo_msg.inserir(conn, chamado_id, 'nota' if interna else 'ti', texto, ator.nome, ator.usuario)
    gravar_anexos(conn, chamado_id, mid, salvos, interno=interna)
    auditar(conn, ator, 'chamado.nota_interna' if interna else 'chamado.responder', 'chamado', chamado_id, None,
            {'mensagem': mid, 'texto': texto, 'anexos': len(salvos)})
    msgs = []
    if not interna:
        repo_portal.marcar_resposta(conn, chamado_id, 'ti')
        repo_portal.marcar_novidade(conn, chamado_id)
    novo = status_depois if status_depois and status_depois != c['status'] else None
    if novo:
        # Um e-mail só por envio: resposta pública + mudança -> o e-mail da resposta (abaixo); conclusão -> o e-mail
        # de conclusão, com a resposta como solução; nota interna + mudança -> o e-mail normal da mudança.
        solucao = texto if novo == CONCLUIDO and not interna else None
        _, msgs = svc.mudar_status(conn, ator, correio, equipamento_de, chamado_id, novo, solucao,
                                   avisar=interna or novo == CONCLUIDO)
    if not interna and novo != CONCLUIDO:
        atual = repo.obter(conn, chamado_id)
        msgs = notif.filtrar(conn, correio, [notif.resposta_ti(correio, atual, ator.nome, texto,
                                                               precisa_de_voce=atual['status'] == AGUARDANDO)])
    return msgs


def ligar_aviso(conn, ator, chamado_id, aviso_id):
    c = repo.obter(conn, chamado_id)
    if not c:
        raise Erro('Chamado não encontrado.')
    if aviso_id is not None and not repo_kb.aviso(conn, aviso_id):
        raise Erro('Aviso não encontrado.')
    if c['aviso_id'] == aviso_id:
        return
    repo_portal.ligar_aviso(conn, chamado_id, aviso_id)
    auditar(conn, ator, 'chamado.ligar_aviso', 'chamado', chamado_id, {'aviso_id': c['aviso_id']}, {'aviso_id': aviso_id})
