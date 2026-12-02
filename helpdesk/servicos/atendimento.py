"""Ações do técnico no console (fase 03): assumir, atribuir, prioridade, categoria, seguir, concluir com solução e
causa, ações em massa, mesclar, dividir, tempo gasto, respostas prontas e artigo a partir da solução.

Mesmas regras de servicos/chamados.py: tudo auditado; quem gera e-mail devolve as mensagens e quem chama envia depois
do commit. Permissão: as rotas checam com @exige; aqui ficam as regras do negócio (ex.: só conta ativa do TI pode
ser responsável).
"""
import re

from ..db import travar
from ..db.repositorios import chamados as repo
from ..db.repositorios import conhecimento as repo_kb
from ..db.repositorios import console as repo_console
from ..db.repositorios import equipamentos as repo_eq
from ..db.repositorios import fila as repo_fila
from ..db.repositorios import mensagens as repo_msg
from ..db.repositorios import portal as repo_portal
from . import automacao, categorias, configuracoes, sla
from . import chamados as svc
from .auditoria import auditar

PENDENTE, ANDAMENTO, AGUARDANDO, CONCLUIDO = svc.PENDENTE, svc.ANDAMENTO, svc.AGUARDANDO, svc.CONCLUIDO
MAX_LOTE = 200


class Erro(Exception):
    """Pedido inválido: a mensagem vai para a tela."""


# ---------------------------------------------------------------- SLA dos chamados mostrados

def anexar_sla(conn, chamados, agora=None):
    """Preenche c['sla'] (servicos/sla.calcular) em cada chamado, com uma consulta só de pausas."""
    if not chamados:
        return chamados
    exp = configuracoes.expediente(conn)
    pols = repo_console.politicas(conn)
    pausas = repo_console.pausas(conn, [c['id'] for c in chamados])
    for c in chamados:
        c['sla'] = sla.calcular(c, sla.politica(pols, c.get('prioridade') or 'normal', c.get('categoria')),
                                pausas.get(c['id'], []), exp, agora)
    return chamados


# ---------------------------------------------------------------- equipe

def tecnicos(conn):
    """Contas ativas do TI: [{'login', 'nome', 'perfil'}] (para atribuir e para as regras)."""
    return [dict(r) for r in conn.execute("SELECT login, nome, perfil FROM usuarios WHERE ativo = 1 AND perfil IN "
                                          "('tecnico', 'admin') ORDER BY nome")]


def ligar_incidente(conn, ator, ids, aviso_id):
    """Liga (ou desliga, aviso_id None) vários chamados a um incidente. -> nº de chamados."""
    from . import portal
    lista = _ids(ids)
    for chamado_id in lista:
        portal.ligar_aviso(conn, ator, chamado_id, aviso_id)
    return len(lista)


def _ids(ids):
    lista = list(dict.fromkeys(int(i) for i in ids if str(i).isdigit()))
    if not lista:
        raise Erro('Selecione pelo menos um chamado.')
    if len(lista) > MAX_LOTE:
        raise Erro(f'Selecione no máximo {MAX_LOTE} chamados de uma vez.')
    return lista


def _obter(conn, chamado_id):
    c = repo.obter(conn, chamado_id)
    if not c:
        raise Erro(f'Chamado #{chamado_id} não encontrado.')
    return c


# ---------------------------------------------------------------- responsável, prioridade, categoria

def atribuir(conn, ator, ids, login):
    """Define o responsável (login de conta ativa do TI) ou tira (login vazio). -> nº de chamados alterados."""
    ids = _ids(ids)
    login = login or None
    nome = None
    if login:
        nome = next((t['nome'] for t in tecnicos(conn) if t['login'] == login), None)
        if not nome:
            raise Erro('Escolha um técnico ativo.')
    travar(conn)
    n = 0
    for chamado_id in ids:
        c = _obter(conn, chamado_id)
        if c['responsavel'] == login:
            continue
        conn.execute('UPDATE chamados SET responsavel = ? WHERE id = ?', (login, chamado_id))
        texto = (f'Atribuído a {nome}.' if login != ator.usuario else f'{nome} assumiu.') if login else 'Sem responsável.'
        repo_msg.inserir(conn, chamado_id, 'nota', texto, ator.nome, ator.usuario)
        auditar(conn, ator, 'chamado.atribuir', 'chamado', chamado_id, {'responsavel': c['responsavel']},
                {'responsavel': login})
        n += 1
    return n


def assumir(conn, ator, correio, ids, forcar=False):
    """Eu viro o responsável; o que estava Pendente vai para Em Andamento (avisa quem abriu). -> (n, mensagens).
    Chamado que já é de outro técnico só muda com forcar=True (confirmado na tela), para ninguém "roubar" sem querer."""
    ids = _ids(ids)
    if not forcar:
        for chamado_id in ids:
            c = _obter(conn, chamado_id)
            if c['responsavel'] and c['responsavel'] != ator.usuario:
                dono = next((t['nome'] for t in tecnicos(conn) if t['login'] == c['responsavel']), c['responsavel'])
                raise Erro(f'O #{chamado_id} já está com {dono}. Para pegar mesmo assim, use Atribuir.')
    atribuir(conn, ator, ids, ator.usuario)
    msgs = []
    for chamado_id in ids:
        c = repo.obter(conn, chamado_id)
        if c and c['status'] == PENDENTE:
            _, m = svc.mudar_status(conn, ator, correio, repo_eq.obter, chamado_id, ANDAMENTO)
            msgs += m
    return len(ids), msgs


def definir_prioridade(conn, ator, ids, prioridade):
    if prioridade not in sla.NOMES_PRIORIDADE:
        raise Erro('Prioridade inválida.')
    ids = _ids(ids)
    travar(conn)
    n = 0
    for chamado_id in ids:
        c = _obter(conn, chamado_id)
        if c['prioridade'] == prioridade and c['prioridade_manual']:
            continue
        conn.execute('UPDATE chamados SET prioridade = ?, prioridade_manual = 1, prioridade_motivo = ?, '
                     'sla_alertas = NULL WHERE id = ?', (prioridade, f'Ajuste manual de {ator.nome}', chamado_id))
        repo_msg.inserir(conn, chamado_id, 'nota', f'Prioridade: {sla.NOMES_PRIORIDADE[prioridade]}.', ator.nome,
                         ator.usuario)
        auditar(conn, ator, 'chamado.prioridade', 'chamado', chamado_id, {'prioridade': c['prioridade']},
                {'prioridade': prioridade, 'manual': True})
        n += 1
    return n


def definir_categoria(conn, ator, chamado_id, categoria):
    if categoria not in categorias.CATEGORIAS:
        raise Erro('Categoria inválida.')
    c = _obter(conn, chamado_id)
    if c['categoria'] == categoria:
        return False
    travar(conn)
    conn.execute('UPDATE chamados SET categoria = ?, sla_alertas = NULL WHERE id = ?', (categoria, chamado_id))
    auditar(conn, ator, 'chamado.categoria', 'chamado', chamado_id, {'categoria': c['categoria']},
            {'categoria': categoria})
    automacao.avaliar(conn, chamado_id)  # regras por categoria passam a valer
    return True


def seguir(conn, ator, chamado_id, sim=True):
    _obter(conn, chamado_id)
    repo_console.seguir(conn, chamado_id, ator.usuario, sim)
    auditar(conn, ator, 'chamado.seguir' if sim else 'chamado.deixar_de_seguir', 'chamado', chamado_id, None,
            {'login': ator.usuario})


# ---------------------------------------------------------------- concluir

def regras_conclusao(conn):
    return configuracoes.obter(conn, 'conclusao'), configuracoes.obter(conn, 'causas')


def validar_conclusao(conn, solucao, causa):
    """Confere a solução e a causa conforme as Configurações. -> (solução limpa, causa ou None)."""
    regras, causas = regras_conclusao(conn)
    solucao = (solucao or '').strip()[:1000]
    causa = (causa or '').strip() or None
    if regras['solucao_obrigatoria'] and len(solucao) < 3:
        raise Erro('Escreva a solução (o que foi feito): ela vai para quem abriu e para o histórico do equipamento.')
    if causa and causa not in causas:
        raise Erro('Escolha uma das causas da lista.')
    if regras['causa_obrigatoria'] and not causa:
        raise Erro('Escolha a causa do problema.')
    return solucao or None, causa


def gravar_causa(conn, ator, chamado_id, causa):
    """Causa do problema (pedida ao concluir), auditada. Valide antes com validar_conclusao."""
    if causa:
        conn.execute('UPDATE chamados SET causa = ? WHERE id = ?', (causa, chamado_id))
        auditar(conn, ator, 'chamado.causa', 'chamado', chamado_id, None, {'causa': causa})


def concluir(conn, ator, correio, chamado_id, solucao, causa):
    """Conclui com solução e causa (e-mail de conclusão para quem abriu e o +1). -> mensagens."""
    solucao, causa = validar_conclusao(conn, solucao, causa)
    _obter(conn, chamado_id)
    travar(conn)
    gravar_causa(conn, ator, chamado_id, causa)
    _, msgs = svc.mudar_status(conn, ator, correio, repo_eq.obter, chamado_id, CONCLUIDO, solucao)
    return msgs


def mudar_status_lote(conn, ator, correio, ids, status, solucao=None, causa=None):
    """Mudança de situação em massa (concluir exige solução/causa como no individual). -> (n, mensagens)."""
    if status not in svc.STATUS:
        raise Erro('Situação inválida.')
    ids = _ids(ids)
    if status == CONCLUIDO:
        solucao, causa = validar_conclusao(conn, solucao, causa)
    msgs, n = [], 0
    for chamado_id in ids:
        c = _obter(conn, chamado_id)
        if c['status'] == status:
            continue
        if status == CONCLUIDO:
            gravar_causa(conn, ator, chamado_id, causa)
        _, m = svc.mudar_status(conn, ator, correio, repo_eq.obter, chamado_id, status,
                                solucao if status == CONCLUIDO else None)
        msgs += m
        n += 1
    return n, msgs


# ---------------------------------------------------------------- mesclar e dividir

def _mesma_pessoa(a, b):
    return svc._mesma_pessoa(a.get('nome'), a.get('email'), b.get('nome'), b.get('email'))


def mesclar(conn, ator, principal_id, outros):
    """Junta duplicados no principal: quem abriu cada duplicado e o +1 dele viram +1 do principal; a conversa do
    duplicado aparece na tela do principal (sem copiar nada); o duplicado é encerrado apontando para o principal.
    Não manda e-mail: quem estava no duplicado recebe a conclusão do principal (como +1). -> nº de mesclados."""
    try:
        principal_id = int(principal_id)
    except (TypeError, ValueError):
        raise Erro('Informe o nº do chamado principal.') from None
    outros = [i for i in _ids(outros) if i != principal_id]
    if not outros:
        raise Erro('Escolha pelo menos um chamado diferente do principal para juntar.')
    travar(conn)
    p = _obter(conn, principal_id)
    if p['mesclado_em']:
        raise Erro(f'O #{principal_id} já foi juntado ao #{p["mesclado_em"]}: use o #{p["mesclado_em"]} como principal.')
    if p['status'] == CONCLUIDO:
        raise Erro(f'O #{principal_id} já está concluído: escolha um chamado aberto como principal.')
    pessoas = [{'nome': p['nome'], 'email': p['email']}] + p['mais_um']
    n = 0
    for chamado_id in outros:
        d = _obter(conn, chamado_id)
        if d['mesclado_em']:
            raise Erro(f'O #{chamado_id} já foi juntado ao #{d["mesclado_em"]}.')
        novos = []
        for pessoa in [{'nome': d['nome'], 'email': d['email']}] + d['mais_um']:
            if not any(_mesma_pessoa(pessoa, q) for q in pessoas):
                repo.inserir_mais_um(conn, principal_id, pessoa['nome'], pessoa.get('email'))
                pessoas.append(pessoa)
                novos.append(pessoa['nome'])
        repo.atualizar_status(conn, chamado_id, CONCLUIDO, f'Mesmo problema do chamado #{principal_id}.', ator.nome)
        conn.execute('UPDATE chamados SET mesclado_em = ? WHERE id = ?', (principal_id, chamado_id))
        repo_portal.fechar(conn, chamado_id)
        svc.registrar_evento(conn, chamado_id, f'Juntado ao chamado #{principal_id} (mesmo problema): o atendimento '
                             'continua por lá e você recebe a resposta.', ator.nome, ator.usuario)
        repo_msg.inserir(conn, principal_id, 'nota',
                         f'Chamado #{chamado_id} ({d["nome"]}) juntado aqui. '
                         + (f'Entraram no +1: {", ".join(novos)}.' if novos else 'Ninguém novo no +1.'),
                         ator.nome, ator.usuario)
        auditar(conn, ator, 'chamado.mesclar', 'chamado', chamado_id, {'status': d['status']},
                {'mesclado_em': principal_id, 'mais_um_novos': novos})
        n += 1
    automacao.avaliar(conn, principal_id)  # mais gente afetada: "3+ pessoas" pode valer agora
    return n


def dividir(conn, ator, chamado_id, descricao, categoria=None, com_equipamento=True):
    """Separa parte do pedido num chamado novo, da mesma pessoa, já com o técnico como responsável. -> novo id."""
    c = _obter(conn, chamado_id)
    descricao = (descricao or '').strip()[:5000]
    if len(descricao) < 5:
        raise Erro('Descreva o que vai para o chamado novo.')
    cat = categoria if categoria in categorias.CATEGORIAS else c['categoria']
    travar(conn)
    novo = repo.inserir(conn, c['nome'], c['email'], descricao, equipamento_codigo=c['equipamento_codigo']
                        if com_equipamento else None, origem='divisao', categoria=cat)
    conn.execute('UPDATE chamados SET dividido_de = ?, responsavel = ?, prioridade = ? WHERE id = ?',
                 (chamado_id, ator.usuario, c['prioridade'], novo))
    svc.registrar_evento(conn, chamado_id, f'Parte do pedido virou o chamado #{novo}: {descricao[:120]}', ator.nome,
                         ator.usuario)
    svc.registrar_evento(conn, novo, f'Separado do chamado #{chamado_id} pelo TI.', ator.nome, ator.usuario)
    auditar(conn, ator, 'chamado.dividir', 'chamado', chamado_id, None, {'novo': novo, 'descricao': descricao})
    automacao.avaliar(conn, novo)
    return novo


# ---------------------------------------------------------------- tempo gasto

def registrar_tempo(conn, ator, chamado_id, minutos, nota=None):
    try:
        minutos = int(str(minutos).strip())
    except ValueError:
        raise Erro('Tempo gasto em minutos (ex.: 15).') from None
    if not 1 <= minutos <= 24 * 60:
        raise Erro('Tempo gasto: de 1 a 1440 minutos.')
    _obter(conn, chamado_id)
    nota = ' '.join((nota or '').split())[:200] or None
    tid = repo_console.registrar_tempo(conn, chamado_id, ator.usuario, minutos, nota)
    auditar(conn, ator, 'chamado.tempo', 'chamado', chamado_id, None, {'minutos': minutos, 'registro': tid})
    return minutos


# ---------------------------------------------------------------- respostas prontas (macros)

VARIAVEIS = {
    '{nome}': 'nome de quem abriu', '{primeiro_nome}': 'primeiro nome de quem abriu',
    '{equipamento}': 'nome do equipamento (ou “seu equipamento”)', '{numero}': 'nº do chamado',
    '{tecnico}': 'seu nome',
}


def preencher(texto, c, eq, ator_nome):
    nome = (c.get('nome') or '').strip()
    valores = {'{nome}': nome, '{primeiro_nome}': nome.split()[0] if nome else '',
               '{equipamento}': (eq['nome'] if eq else None) or c.get('equipamento_codigo') or 'seu equipamento',
               '{numero}': f'#{c["id"]}', '{tecnico}': ator_nome or ''}
    return re.sub(r'\{[a-z_]+\}', lambda m: valores.get(m.group(0), m.group(0)), texto or '')


def _ler_macro(form):
    titulo = ' '.join((form.get('titulo') or '').split())[:80]
    texto = (form.get('texto') or '').strip()[:4000]
    status = form.get('status_depois') or None
    if len(titulo) < 3 or len(texto) < 3:
        raise Erro('Preencha o título e o texto da resposta pronta.')
    if status and status not in svc.STATUS:
        raise Erro('Situação inválida.')
    interna = form.get('interna') == '1'
    if interna and status == AGUARDANDO:
        raise Erro('Nota interna não pode pedir resposta ao colaborador.')
    if status == CONCLUIDO:
        raise Erro('Para concluir, use o botão Concluir (ele pede a solução e a causa).')
    return {'titulo': titulo, 'texto': texto, 'status_depois': status, 'interna': 1 if interna else 0}


def salvar_macro(conn, ator, macro_id, form, da_equipe=False):
    """da_equipe=True só para quem tem config.gerenciar (a rota confere). -> id."""
    dados = _ler_macro(form)
    if macro_id:
        m = repo_console.macro(conn, macro_id)
        if not m or not pode_editar_macro(m, ator.usuario, da_equipe):
            raise Erro('Resposta pronta não encontrada.')
        repo_console.atualizar_macro(conn, macro_id, dados)
        auditar(conn, ator, 'macro.editar', 'macro', macro_id, {'titulo': m['titulo']}, dados)
        return macro_id
    novo = repo_console.inserir_macro(conn, dados, None if da_equipe else ator.usuario)
    auditar(conn, ator, 'macro.criar', 'macro', novo, None, {**dados, 'equipe': da_equipe})
    return novo


def pode_editar_macro(m, login, admin):
    return m['dono'] == login or (m['dono'] is None and admin)


def excluir_macro(conn, ator, macro_id, admin=False):
    m = repo_console.macro(conn, macro_id)
    if not m or not pode_editar_macro(m, ator.usuario, admin):
        return False
    repo_console.excluir_macro(conn, macro_id)
    auditar(conn, ator, 'macro.excluir', 'macro', macro_id, {'titulo': m['titulo']}, {'excluida': True})
    return True


# ---------------------------------------------------------------- base de conhecimento

def artigo_da_solucao(conn, ator, chamado_id):
    """Rascunho de artigo da Ajuda a partir de um chamado concluído (título + solução). -> id do artigo."""
    c = _obter(conn, chamado_id)
    if c['status'] != CONCLUIDO or not c['solucao']:
        raise Erro('Só chamados concluídos com solução viram artigo.')
    from . import conhecimento
    titulo = (c['problema'] or (c['descricao'] or '').split('\n')[0])[:110].strip() or f'Chamado #{chamado_id}'
    slug = conhecimento.gerar_slug(titulo)
    base, n = slug, 2
    while repo_kb.slug_existe(conn, slug):
        slug, n = f'{base}-{n}', n + 1
    passos = '\n'.join(linha.strip() for linha in c['solucao'].splitlines() if linha.strip())
    artigo_id = repo_kb.inserir_artigo(conn, slug, {
        'titulo': titulo, 'resumo': f'Como o TI resolveu (chamado #{chamado_id}). Revise antes de publicar.',
        'passos': passos, 'categoria': c['categoria'], 'palavras': c['problema'] or '', 'publicado': 0}, ator.usuario)
    auditar(conn, ator, 'conhecimento.criar', 'artigo', artigo_id, None, {'de_chamado': chamado_id, 'titulo': titulo})
    return artigo_id


# ---------------------------------------------------------------- dados da tela do chamado

def painel_lateral(conn, c):
    """Equipamento (com últimos chamados) e a pessoa (outros abertos)."""
    eq = repo_eq.obter(conn, c['equipamento_codigo']) if c['equipamento_codigo'] else None
    hist = []
    if eq:
        hist = [h for h in repo.historico_equipamento(conn, eq['codigo']) if h['id'] != c['id']][:5]
    return {'eq': dict(eq) if eq else None, 'eq_hist': hist,
            'outros': repo_fila.outros_abertos_da_pessoa(conn, c['email'], c['id'])}
