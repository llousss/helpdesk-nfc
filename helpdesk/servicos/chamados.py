"""Regras dos chamados: abrir (formulário e etiqueta), +1, mudar status, excluir (lógico).

As funções que geram e-mail devolvem as mensagens em vez de enviar: quem chama envia DEPOIS do commit, para nunca
avisar sobre algo que não foi gravado.
"""
import re

from ..db.repositorios import anexos as repo_anexos
from ..db.repositorios import chamados as repo
from ..db.repositorios import mensagens as repo_msg
from ..db.repositorios import portal as repo_portal
from . import automacao
from . import categorias as cats
from . import equipamentos as eqs
from . import notificacoes as notif
from .auditoria import auditar, diferenca

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
STATUS = repo.STATUS
PENDENTE, ANDAMENTO, AGUARDANDO, CONCLUIDO = repo.PENDENTE, repo.ANDAMENTO, repo.AGUARDANDO, repo.CONCLUIDO


MSG_OUTRO_EQUIPAMENTO = 'Esse chamado não é deste equipamento. Recarregue a página.'


class Erro(Exception):
    """Pedido inválido: a mensagem vai para a tela."""


# ---------------------------------------------------------------- formulário comum

def ler_formulario(form):
    nome = ' '.join(form.get('nome', '').split())[:120]
    email = form.get('email', '').strip()[:200]
    descricao = form.get('descricao', '').strip()[:5000]
    return nome, email, descricao


def validar_formulario(nome, email, descricao):
    if not nome or not email or not descricao:
        return 'Preencha nome, e-mail e a descrição do problema.'
    if not EMAIL_RE.match(email):
        return 'O e-mail não parece certo. Confira e tente de novo.'
    return None


def abrir_pelo_formulario(conn, correio, nome, email, descricao, etiqueta='', imagens=(), videos=(), categoria=None,
                          equipamento=None, originais=None, origem='formulario'):
    """Chamado do formulário/portal. `etiqueta`: código que veio de uma etiqueta não cadastrada; `equipamento`: linha
    do equipamento escolhido no passo 2 (ou None). -> (id, mensagens)"""
    if etiqueta and not equipamento:  # veio de uma etiqueta que não está no inventário: avisa o TI para cadastrar
        descricao = f'[Etiqueta {etiqueta} não cadastrada] {descricao}'
    novo_id = repo.inserir(conn, nome, email, descricao, list(imagens), list(videos),
                           equipamento['codigo'] if equipamento else None, None, origem,
                           cats.valida(categoria) if categoria else None, originais)
    automacao.avaliar(conn, novo_id)
    c = repo.obter(conn, novo_id)
    msgs = [notif.confirmacao(c, equipamento, notif.link_chamado(correio, novo_id)),
            notif.aviso_admin_novo(correio, c, equipamento)]
    return novo_id, notif.filtrar(conn, correio, msgs)


# ---------------------------------------------------------------- etiqueta (QR / NFC)

def ler_identidade(form, email_obrigatorio):
    nome = ' '.join(form.get('nome', '').split())[:80]
    email = form.get('email', '').strip()[:120]
    erros = []
    if not nome:
        erros.append('Informe seu nome.')
    if email and not EMAIL_RE.match(email):
        erros.append('O e-mail não parece certo. Confira e tente de novo.')
    elif email_obrigatorio and not email:
        erros.append('Informe seu e-mail para receber a confirmação.')
    return nome, email, erros


def validar_problema(eq, problema, detalhe):
    if problema not in eqs.problemas_do(eq['tipo']):
        return 'Toque no botão do problema.'
    if problema == 'Outro' and not detalhe:
        return 'Conte em poucas palavras qual é o problema.'
    return None


def repetido(conn, email, eq, problema):
    """Duplo toque ou reenvio do mesmo formulário: devolve o id do chamado já aberto (ou None)."""
    r = repo.recente_igual(conn, email, eq['codigo'], problema)
    return r['id'] if r else None


def abrir_pela_etiqueta(conn, correio, eq, nome, email, problema, detalhe, foto=None):
    descricao = problema if problema != 'Outro' else 'Outro problema'
    if detalhe:
        descricao += ': ' + detalhe
    novo_id = repo.inserir(conn, nome, email, descricao, [foto] if foto else [], [], eq['codigo'], problema,
                           'etiqueta', cats.da_etiqueta(eq['tipo']))
    automacao.avaliar(conn, novo_id)
    c = repo.obter(conn, novo_id)
    msgs = [notif.confirmacao(c, eq, notif.link_chamado(correio, novo_id)), notif.aviso_admin_novo(correio, c, eq)]
    return novo_id, notif.filtrar(conn, correio, msgs)


def _mesma_pessoa(a_nome, a_email, b_nome, b_email):
    if a_email and b_email:  # os dois deixaram e-mail: só o e-mail decide (homônimos são pessoas diferentes)
        return a_email.strip().lower() == b_email.strip().lower()
    return bool(a_nome and b_nome) and ' '.join(a_nome.lower().split()) == ' '.join(b_nome.lower().split())


def apoiar(conn, correio, chamado_id, eq, nome, email):
    """"Também estou com esse problema" (+1). -> (situação, chamado, mensagens).

    situação: 'ok', 'ja' (a pessoa já está no chamado), 'fechado' ou 'inexistente' (inclui excluído e chamado de
    outro equipamento). O TI recebe UM aviso quando o chamado chega a PESSOAS_ALERTA pessoas.
    """
    c = repo.obter(conn, chamado_id) if chamado_id else None
    if not c or c['equipamento_codigo'] != eq['codigo']:
        return 'inexistente', None, []
    if c['status'] not in repo.ABERTOS:
        return 'fechado', c, []
    if _mesma_pessoa(nome, email, c['nome'], c['email']) or any(
            _mesma_pessoa(nome, email, p['nome'], p['email']) for p in c['mais_um']):
        return 'ja', c, []
    repo.inserir_mais_um(conn, chamado_id, nome, email)
    automacao.avaliar(conn, chamado_id)
    c = repo.obter(conn, chamado_id)
    msgs = []
    if 1 + len(c['mais_um']) == notif.PESSOAS_ALERTA:
        msgs.append(notif.aviso_admin_prioridade(correio, c, eq, notif.PESSOAS_ALERTA))
    return 'ok', c, msgs


# ---------------------------------------------------------------- TI

def texto_evento(antes, depois, quem):
    """Frase curta da linha do tempo para a mudança de situação (vista pelo colaborador e pelo TI)."""
    novo = depois['status']
    if novo == ANDAMENTO:
        return f'Atendimento iniciado por {quem}.' if not antes['data_inicio'] else 'Voltou para atendimento.'
    if novo == AGUARDANDO:
        return 'Aguardando resposta de quem abriu.'
    if novo == CONCLUIDO:
        return f'Resolvido por {quem}.' + (f'\nSolução: {depois["solucao"]}' if depois['solucao'] else '')
    return 'Voltou para a fila do TI.'


def registrar_evento(conn, chamado_id, texto, autor=None, autor_id=None, novidade=True):
    repo_msg.inserir(conn, chamado_id, 'evento', texto, autor, autor_id)
    if novidade:
        repo_portal.marcar_novidade(conn, chamado_id)


def mudar_status(conn, ator, correio, equipamento_de, chamado_id, status, solucao=None, avisar=True):
    """Muda o status (auditado, com evento na linha do tempo). E-mails: Em Andamento e Aguardando avisam quem abriu;
    Concluído avisa quem abriu e o +1 com e-mail. avisar=False: quem chamou manda o próprio e-mail (resposta + status).

    `equipamento_de(conn, codigo)` busca o equipamento para o texto do e-mail. -> (antes, mensagens) ou (None, []).
    """
    if status not in STATUS:
        raise Erro('Status inválido.')
    antes = repo.obter(conn, chamado_id)
    if not antes:
        return None, []
    repo.atualizar_status(conn, chamado_id, status, solucao, quem=ator.nome)
    if antes['status'] == CONCLUIDO and status != CONCLUIDO:  # reaberto pelo TI (como o "ainda não resolveu")
        conn.execute('UPDATE chamados SET reaberturas = reaberturas + 1, sla_alertas = NULL WHERE id = ?',
                     (chamado_id,))
    if status == ANDAMENTO and not antes.get('responsavel') and ator.papel in ('tecnico', 'admin'):
        conn.execute('UPDATE chamados SET responsavel = ? WHERE id = ?', (ator.usuario, chamado_id))
    depois = repo.obter(conn, chamado_id)
    campos = ['status', 'solucao', 'atendido_por', 'data_inicio', 'data_conclusao', 'fechado_em', 'responsavel']
    a, d = diferenca({k: antes[k] for k in campos}, {k: depois[k] for k in campos})
    if d:
        auditar(conn, ator, 'chamado.status', 'chamado', chamado_id, a, d)
    msgs = []
    if status != antes['status']:
        registrar_evento(conn, chamado_id, texto_evento(antes, depois, ator.nome or ator.usuario or 'TI'),
                         ator.nome, ator.usuario)
        eq = equipamento_de(conn, depois['equipamento_codigo'])
        link = notif.link_chamado(correio, chamado_id)
        if not avisar:
            msgs = []
        elif status == ANDAMENTO:
            msgs = [notif.em_analise(depois, eq, link)]
        elif status == AGUARDANDO:
            msgs = [notif.precisamos_de_voce(correio, depois)]
        elif status == CONCLUIDO:
            msgs = notif.destinatarios_conclusao(depois, eq, depois['solucao'], link)
    return antes, notif.filtrar(conn, correio, msgs)


def excluir(conn, ator, chamado_id):
    """Exclusão lógica: some das listas, fica no banco (e os arquivos, na pasta) para auditoria. -> bool."""
    c = repo.obter(conn, chamado_id)
    if not c:
        return False
    repo.marcar_excluido(conn, chamado_id, ator.usuario)
    auditar(conn, ator, 'chamado.excluir', 'chamado', chamado_id,
            {'status': c['status'], 'nome': c['nome'], 'email': c['email'], 'descricao': c['descricao'],
             'equipamento': c['equipamento_codigo'],
             'anexos': c['anexos']['imagens'] + c['anexos']['videos']}, {'excluido': True})
    return True


def excluir_anexo(conn, ator, anexo_id):
    """Exclusão lógica de um anexo (o arquivo continua na pasta). Ainda sem tela: fica para as fases 03/04."""
    a = repo_anexos.obter(conn, anexo_id)
    if not a or a['excluido_em']:
        return False
    repo_anexos.marcar_excluido(conn, anexo_id, ator.usuario)
    auditar(conn, ator, 'anexo.excluir', 'anexo', anexo_id,
            {'chamado_id': a['chamado_id'], 'arquivo': a['arquivo'], 'tipo': a['tipo']}, {'excluido': True})
    return True
