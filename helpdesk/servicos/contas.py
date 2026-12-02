"""Contas da equipe de TI (um login por pessoa), tabela `usuarios` do helpdesk.db.

Perfis que se cadastram hoje: técnico e administrador (os papéis colaborador e gestor da matriz de permissões
chegam com o login do colaborador, fase 02, e com os relatórios, fase 08).

Login: minúsculas, números, ponto, hífen e sublinhado (2 a 30, começando por letra).
Trocar a senha, o perfil ou desativar encerra as sessões abertas daquele usuário (campo `versao`): o app confere o
usuário a cada requisição, então a mudança vale na hora, inclusive se feita pelo painel do servidor (usuarios.py json).

Primeiro acesso: enquanto não existe administrador ativo, o login antigo do .env (ADMIN_USER/ADMIN_SENHA) funciona e
vira administrador. Depois disso o .env não abre mais a área do TI (volta a valer se ficar sem administrador ativo).

Toda mudança é auditada (servicos/auditoria.py) na mesma transação. As funções recebem a conexão do chamador e
pegam a trava de escrita antes de decidir (ex.: "sobra pelo menos um administrador?").
"""
import hashlib
import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from werkzeug.security import check_password_hash, generate_password_hash

from ..datas import FORMATO, agora
from ..db import travar
from ..db.repositorios import chamados as repo_chamados
from ..db.repositorios import usuarios as repo
from ..seguranca import senhas
from .auditoria import Ator, auditar, diferenca

PERFIS = ('tecnico', 'admin')
NOMES_PERFIL = {'tecnico': 'Técnico', 'admin': 'Administrador'}
RE_LOGIN = re.compile(r'^[a-z][a-z0-9._-]{1,29}$')
RE_EMAIL = re.compile(r'^[^@\s]{1,64}@[a-z0-9.-]{1,190}\.[a-z]{2,}$')
SENHA_MIN = senhas.MINIMO  # 12 desde a fase 04; senhas antigas mais curtas valem até a próxima troca
CONVITE_HORAS = 72
# Hash qualquer para gastar o mesmo tempo quando o login não existe (não revelar quem existe).
_HASH_FALSO = generate_password_hash('nao-existe-' + 'x' * 16)


class Erro(Exception):
    """Erro de validação: a mensagem vai para a tela."""


def _versao_nova():
    """Versão inicial aleatória: um login removido e recriado não reaproveita cookies da conta antiga."""
    return secrets.randbelow(2 ** 31) + 1


def publico(r):
    d = {k: r[k] for k in repo.COLUNAS_PUBLICAS}
    d['ativo'] = bool(r['ativo'])
    d['admin'] = r['perfil'] == 'admin'
    d['papel'] = r['perfil']
    return d


# ---------------------------------------------------------------- leitura

def obter(conn, login):
    r = repo.obter(conn, (login or '').strip().lower())
    return publico(r) if r else None


def listar(conn):
    return [publico(r) for r in repo.listar(conn)]


def existe_algum(conn):
    return repo.existe_algum(conn)


def existe_admin(conn):
    """Há administrador ativo? Sem nenhum, o login do .env volta a valer (primeiro acesso ou recuperação)."""
    return repo.admins_ativos(conn) > 0


# ---------------------------------------------------------------- validação

def _validar_senha(senha, login=None, nome=None):
    problema = senhas.problema(senha, login, nome)
    if problema:
        raise Erro(problema)


def _validar_email(email, obrigatorio=False):
    email = (email or '').strip().lower() if isinstance(email, str) else ''
    if not email:
        if obrigatorio:
            raise Erro('Informe o e-mail da pessoa (o convite vai para ele).')
        return None
    if not RE_EMAIL.match(email):
        raise Erro('E-mail inválido.')
    return email


def _validar_perfil(perfil):
    if perfil not in PERFIS:
        raise Erro('Perfil inválido.')


def _validar_nome(nome):
    nome = ' '.join(nome.split()) if isinstance(nome, str) else ''
    if not nome or len(nome) > 60:
        raise Erro('Informe o nome (até 60 caracteres).')
    return nome


def normalizar_login(login):
    login = (login or '').strip().lower() if isinstance(login, str) else ''
    if not RE_LOGIN.match(login):
        raise Erro('Login: minúsculas, números, ponto, hífen ou sublinhado (2 a 30, começando por letra; sem espaço).')
    return login


# ---------------------------------------------------------------- autenticação

def autenticar(conn, login, senha, ip=None):
    """Usuário (dict público) se login/senha conferem e ele está ativo; senão None. Audita sucesso e falha."""
    login = (login or '').strip().lower()
    r = repo.obter(conn, login)
    if r is None:
        check_password_hash(_HASH_FALSO, senha or '')
        registrar_falha_login(conn, login, ip)
        return None
    if not check_password_hash(r['hash'], senha or '') or not r['ativo'] or r['convite_hash']:
        registrar_falha_login(conn, login, ip)
        return None
    return publico(r)


def registrar_login(conn, u, ip=None, mfa=False):
    """Login completo (senha + app autenticador, quando a conta tem): último acesso e auditoria."""
    repo.atualizar(conn, u['login'], {'ultimo_login': agora()})
    auditar(conn, Ator(u['login'], u['perfil'], ip), 'login.ok', 'usuario', u['login'], None,
            {'app_autenticador': bool(mfa)})


def registrar_falha_login(conn, login, ip=None, etapa='senha'):
    """Senha (ou código do app) errada. O texto digitado como login só vai inteiro para a auditoria quando é um
    login que existe; senão vai mascarado (pode ser uma senha digitada no campo errado)."""
    login = (login or '').strip().lower()[:60]
    if login and repo.obter(conn, login) is None:
        login = f'{login[:2]}*({len(login)})'
    auditar(conn, Ator(login or None, 'anonimo', ip), 'login.falha', 'usuario', login or None, None,
            {'etapa': etapa} if etapa != 'senha' else None)


def criar_primeiro_admin(conn, login, senha, ip=None):
    """Sem nenhum administrador ativo, o login do .env vira administrador (cria a conta ou promove/reativa a
    existente com esse login). Devolve None se já existe administrador ativo."""
    login = (login or 'admin').strip().lower()
    if not RE_LOGIN.match(login):
        login = 'admin'
    travar(conn)
    if repo.admins_ativos(conn):
        return None
    quando = agora()
    antes = repo.obter(conn, login)
    if antes:
        repo.atualizar(conn, login, {'perfil': 'admin', 'ativo': 1, 'hash': generate_password_hash(senha),
                                     'versao': _versao_nova(), 'alterado_em': quando, 'ultimo_login': quando})
    else:
        repo.inserir(conn, login, 'Administrador', generate_password_hash(senha), 'admin', _versao_nova(), quando,
                     ultimo_login=quando)
    auditar(conn, Ator(login, 'admin', ip), 'equipe.primeiro_admin', 'usuario', login,
            {'perfil': antes['perfil'], 'ativo': bool(antes['ativo'])} if antes else None,
            {'perfil': 'admin', 'ativo': True, 'origem': 'ADMIN_USER/ADMIN_SENHA do .env'})
    return obter(conn, login)


# ---------------------------------------------------------------- gestão (tela Equipe, painel, linha de comando)

def criar(conn, ator, login, nome, perfil, senha, email=None):
    login = normalizar_login(login)
    nome = _validar_nome(nome)
    _validar_perfil(perfil)
    _validar_senha(senha, login, nome)
    email = _validar_email(email)
    travar(conn)
    try:
        repo.inserir(conn, login, nome, generate_password_hash(senha), perfil, _versao_nova(), agora(), email=email)
    except sqlite3.IntegrityError:
        raise Erro(f'Já existe o usuário {login}.') from None
    auditar(conn, ator, 'equipe.criar', 'usuario', login, None, {'nome': nome, 'perfil': perfil, 'email': email})
    return obter(conn, login)


def _hash_convite(token):
    return hashlib.sha256(('hd-convite:' + (token or '')).encode('utf-8')).hexdigest()


def convidar(conn, ator, login, nome, perfil, email):
    """Cria a conta sem senha utilizável e devolve (conta, token do link). A pessoa define a senha pelo link
    (/convite/<token>, vale CONVITE_HORAS) e, se o perfil exigir, cadastra o app autenticador em seguida.
    Convidar de novo quem ainda não aceitou gera um link novo (o anterior para de valer)."""
    login = normalizar_login(login)
    nome = _validar_nome(nome)
    _validar_perfil(perfil)
    email = _validar_email(email, obrigatorio=True)
    token = secrets.token_urlsafe(32)
    ate = (datetime.now(UTC) + timedelta(hours=CONVITE_HORAS)).strftime(FORMATO)
    travar(conn)
    r = repo.obter(conn, login)
    if r is not None:
        if not r['convite_hash']:
            raise Erro(f'Já existe o usuário {login}.')
        if r['perfil'] == 'admin' and perfil != 'admin' and r['ativo'] and not repo.admins_ativos(conn, exceto=login):
            raise Erro('Precisa sobrar pelo menos um administrador ativo.')
        repo.atualizar(conn, login, {'convite_hash': _hash_convite(token), 'convite_ate': ate, 'nome': nome,
                                     'email': email, 'perfil': perfil, 'alterado_em': agora()})
        auditar(conn, ator, 'equipe.convite_reenviar', 'usuario', login, None, {'email': email, 'perfil': perfil})
    else:
        repo.inserir(conn, login, nome, generate_password_hash(secrets.token_urlsafe(32)), perfil, _versao_nova(),
                     agora(), email=email, convite_hash=_hash_convite(token), convite_ate=ate)
        auditar(conn, ator, 'equipe.convidar', 'usuario', login, None, {'nome': nome, 'perfil': perfil, 'email': email})
    return obter(conn, login), token


def reenviar_convite(conn, ator, login):
    r = repo.obter(conn, (login or '').strip().lower())
    if r is None or not r['convite_hash']:
        raise Erro('Esse usuário não tem convite pendente.')
    return convidar(conn, ator, r['login'], r['nome'], r['perfil'], r['email'])


def convite_valido(conn, token):
    """Conta (dict) do convite, se o link ainda vale; senão None."""
    r = repo.por_convite(conn, _hash_convite(token)) if token else None
    if r is None or not r['ativo'] or (r['convite_ate'] or '') < agora():
        return None
    return publico(r)


def aceitar_convite(conn, token, senha, ip=None):
    """A pessoa define a própria senha pelo link do convite. Devolve a conta."""
    travar(conn)
    u = convite_valido(conn, token)
    if u is None:
        raise Erro('Este convite expirou ou já foi usado. Peça um novo ao administrador.')
    _validar_senha(senha, u['login'], u['nome'])
    quando = agora()
    repo.atualizar(conn, u['login'], {'hash': generate_password_hash(senha), 'convite_hash': None, 'convite_ate': None,
                                      'senha_alterada_em': quando, 'alterado_em': quando, 'versao': None})
    auditar(conn, Ator(u['login'], u['perfil'], ip), 'equipe.convite_aceito', 'usuario', u['login'])
    return obter(conn, u['login'])


def abertos_por_responsavel(conn):
    """{login: nº de chamados abertos sob responsabilidade dele}."""
    return repo.abertos_por_responsavel(conn, repo_chamados.ABERTOS)


def transferir_chamados(conn, ator, de_login, para_login):
    """Chamados abertos de quem sai vão para outra pessoa (ou ficam sem responsável: para_login=None)."""
    ids = repo.transferir_abertos(conn, de_login, para_login, repo_chamados.ABERTOS)
    if ids:
        auditar(conn, ator, 'equipe.transferir', 'usuario', de_login, None,
                {'para': para_login or '(sem responsável)', 'chamados': ids})
    return ids


def alterar(conn, ator, login, nome=None, perfil=None, ativo=None, senha=None, email=None):
    """Muda só o que vier (None = não mexe). Perfil, ativo e senha encerram as sessões do usuário."""
    login = (login or '').strip().lower()
    travar(conn)
    r = repo.obter(conn, login)
    if r is None:
        raise Erro('Usuário não encontrado.')
    campos, sair = {}, False
    antes, depois = {}, {}
    if nome is not None:
        campos['nome'] = _validar_nome(nome)
        antes['nome'], depois['nome'] = r['nome'], campos['nome']
    if email is not None and (_validar_email(email) or None) != r['email']:
        campos['email'] = _validar_email(email)
        antes['email'], depois['email'] = r['email'], campos['email']
    if perfil is not None and perfil != r['perfil']:
        _validar_perfil(perfil)
        campos['perfil'] = perfil
        antes['perfil'], depois['perfil'] = r['perfil'], perfil
        sair = True
    if ativo is not None and bool(ativo) != bool(r['ativo']):
        campos['ativo'] = 1 if ativo else 0
        campos['desativado_em'] = None if ativo else agora()
        antes['ativo'], depois['ativo'] = bool(r['ativo']), bool(ativo)
        sair = True
    if senha is not None:
        _validar_senha(senha, login, campos.get('nome') or r['nome'])
        campos['hash'] = generate_password_hash(senha)
        campos['senha_alterada_em'] = agora()
        campos['convite_hash'] = campos['convite_ate'] = None
        antes['senha'], depois['senha'] = None, 'redefinida'
        sair = True
    deixa_de_ser_admin = r['perfil'] == 'admin' and r['ativo'] and (
        (perfil is not None and perfil != 'admin') or ativo is False)
    if deixa_de_ser_admin and not repo.admins_ativos(conn, exceto=login):
        raise Erro('Precisa sobrar pelo menos um administrador ativo.')
    if campos:
        if sair:
            campos['versao'] = None  # incrementa: derruba as sessões abertas
        campos['alterado_em'] = agora()
        repo.atualizar(conn, login, campos)
        mudou_a, mudou_d = diferenca(antes, depois)
        if mudou_d:
            acao = 'equipe.senha' if set(mudou_d) == {'senha'} else 'equipe.alterar'
            auditar(conn, ator, acao, 'usuario', login, mudou_a, mudou_d)
    return obter(conn, login)


def trocar_propria_senha(conn, ator, login, atual, nova):
    r = repo.obter(conn, login)
    if r is None or not check_password_hash(r['hash'], atual or ''):
        raise Erro('Senha atual incorreta.')
    return alterar(conn, ator, login, senha=nova)


def remover(conn, ator, login):
    login = (login or '').strip().lower()
    travar(conn)
    r = repo.obter(conn, login)
    if r is None:
        raise Erro('Usuário não encontrado.')
    if r['perfil'] == 'admin' and r['ativo'] and not repo.admins_ativos(conn, exceto=login):
        raise Erro('Precisa sobrar pelo menos um administrador ativo.')
    repo.remover(conn, login)
    auditar(conn, ator, 'equipe.remover', 'usuario', login,
            {'nome': r['nome'], 'perfil': r['perfil'], 'ativo': bool(r['ativo'])}, None)
