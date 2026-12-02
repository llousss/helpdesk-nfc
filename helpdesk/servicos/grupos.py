"""Grupos/filas da equipe de TI (fase 04): ex.: "Infra", "Sistemas".

- O administrador cria, renomeia, desativa e escolhe os membros (técnicos e administradores ativos).
- Um chamado pode ficar com um grupo (além do responsável): quem atende escolhe na tela do chamado ou em massa na
  fila. A fila filtra por grupo e tem a visão "Meus grupos" (abertos dos grupos de que eu sou membro).
- Grupo desativado some dos seletores e da visão "Meus grupos", mas continua nos chamados antigos.
Tudo auditado ('grupo.criar', 'grupo.alterar', 'grupo.membros', 'chamado.grupo') na mesma transação.
"""
from ..datas import agora
from ..db import travar
from ..db.repositorios import chamados as repo_chamados
from ..db.repositorios import grupos as repo
from ..db.repositorios import mensagens as repo_msg
from . import atendimento
from .auditoria import auditar

MAX_LOTE = 200


class Erro(Exception):
    """Mensagem para a tela."""


def _nome(nome):
    nome = ' '.join(nome.split()) if isinstance(nome, str) else ''
    if len(nome) < 2 or len(nome) > 40:
        raise Erro('Dê um nome ao grupo (2 a 40 caracteres, ex.: Infra).')
    return nome


def _descricao(texto):
    texto = ' '.join(texto.split()) if isinstance(texto, str) else ''
    return texto[:200] or None


def listar(conn, so_ativos=False):
    lista = repo.listar(conn, so_ativos)
    membros = repo.todos_membros(conn)
    for g in lista:
        g['membros'] = membros.get(g['id'], [])
        g['ativo'] = bool(g['ativo'])
    return lista


def ativos(conn):
    """[{'id', 'nome'}] para os seletores (tela do chamado, fila, ações em massa)."""
    return [{'id': g['id'], 'nome': g['nome']} for g in repo.listar(conn, so_ativos=True)]


def obter(conn, grupo_id):
    return repo.obter(conn, grupo_id)


def meus(conn, login):
    return repo.do_membro(conn, login)


def criar(conn, ator, nome, descricao=None):
    nome = _nome(nome)
    descricao = _descricao(descricao)
    travar(conn)
    if repo.por_nome(conn, nome):
        raise Erro(f'Já existe o grupo “{nome}”.')
    grupo_id = repo.inserir(conn, nome, descricao, agora(), ator.usuario)
    auditar(conn, ator, 'grupo.criar', 'grupo', grupo_id, None, {'nome': nome, 'descricao': descricao})
    return grupo_id


def alterar(conn, ator, grupo_id, nome=None, descricao=None, ativo=None):
    """Muda só o que vier (None = não mexe)."""
    travar(conn)
    g = repo.obter(conn, grupo_id)
    if g is None:
        raise Erro('Grupo não encontrado.')
    novo = {'nome': g['nome'], 'descricao': g['descricao'], 'ativo': bool(g['ativo'])}
    if nome is not None:
        novo['nome'] = _nome(nome)
        outro = repo.por_nome(conn, novo['nome'])
        if outro and outro['id'] != g['id']:
            raise Erro(f'Já existe o grupo “{novo["nome"]}”.')
    if descricao is not None:
        novo['descricao'] = _descricao(descricao)
    if ativo is not None:
        novo['ativo'] = bool(ativo)
    antes = {k: (bool(g[k]) if k == 'ativo' else g[k]) for k in novo}
    mudou = {k for k in novo if novo[k] != antes[k]}
    if not mudou:
        return False
    repo.atualizar(conn, g['id'], novo['nome'], novo['descricao'], novo['ativo'], agora())
    auditar(conn, ator, 'grupo.alterar', 'grupo', g['id'], {k: antes[k] for k in sorted(mudou)},
            {k: novo[k] for k in sorted(mudou)})
    return True


def definir_membros(conn, ator, grupo_id, logins):
    """Troca a lista de membros. Só contas ativas do TI (técnico/administrador)."""
    travar(conn)
    g = repo.obter(conn, grupo_id)
    if g is None:
        raise Erro('Grupo não encontrado.')
    validos = {t['login'] for t in atendimento.tecnicos(conn)}
    pedidos = list(dict.fromkeys(str(x) for x in logins))
    invalidos = [x for x in pedidos if x not in validos]
    if invalidos:
        raise Erro('Escolha só técnicos ou administradores ativos.')
    antes = repo.membros(conn, g['id'])
    if set(antes) == set(pedidos):
        return False
    repo.trocar_membros(conn, g['id'], pedidos, agora())
    auditar(conn, ator, 'grupo.membros', 'grupo', g['id'], {'membros': sorted(antes)}, {'membros': sorted(pedidos)})
    return True


def definir_do_chamado(conn, ator, ids, grupo_id):
    """Põe os chamados num grupo ativo (ou tira: grupo_id None/''). -> nº de chamados alterados."""
    ids = list(dict.fromkeys(int(i) for i in ids if str(i).isdigit()))
    if not ids:
        raise Erro('Selecione pelo menos um chamado.')
    if len(ids) > MAX_LOTE:
        raise Erro(f'Selecione no máximo {MAX_LOTE} chamados de uma vez.')
    grupo = None
    if grupo_id not in (None, '', 0, '0'):
        try:
            grupo = repo.obter(conn, int(grupo_id))
        except (TypeError, ValueError):
            grupo = None
        if grupo is None or not grupo['ativo']:
            raise Erro('Escolha um grupo ativo.')
    novo_id = grupo['id'] if grupo else None
    travar(conn)
    n = 0
    for chamado_id in ids:
        c = repo_chamados.obter(conn, chamado_id)
        if not c:
            raise Erro(f'Chamado #{chamado_id} não encontrado.')
        if c.get('grupo_id') == novo_id:
            continue
        anterior = repo.obter(conn, c['grupo_id']) if c.get('grupo_id') else None
        repo.definir_do_chamado(conn, chamado_id, novo_id)
        texto = f'Grupo: {grupo["nome"]}.' if grupo else 'Sem grupo.'
        repo_msg.inserir(conn, chamado_id, 'nota', texto, ator.nome, ator.usuario)
        auditar(conn, ator, 'chamado.grupo', 'chamado', chamado_id,
                {'grupo': anterior['nome'] if anterior else None}, {'grupo': grupo['nome'] if grupo else None})
        n += 1
    return n
