"""Sessões do TI guardadas no servidor (fase 04).

O cookie (assinado pelo Flask) leva só um token aleatório de 32 bytes; o banco guarda o SHA-256 dele, o login, a
versão da conta no momento do login, IP, navegador, último uso e prazos. A cada requisição a sessão é conferida aqui:
encerrada, expirada (inatividade de SESSAO_HORAS ou prazo máximo de MAX_DIAS) ou com a conta mudada (senha, perfil,
desativação: `versao`) não vale. Assim a pessoa e o administrador listam e encerram sessões, e a reautenticação
(senha + código, validade curta) fica presa a uma sessão só.
"""
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from ..datas import FORMATO, agora, ha
from ..db import travar
from ..db.repositorios import sessoes as repo
from .auditoria import auditar

MAX_DIAS = 7            # prazo máximo de uma sessão do TI, mesmo em uso
USO_GRAVAR_S = 60       # último uso é gravado no máximo uma vez por minuto
NAVEGADOR_MAX = 120


def _daqui(**delta):
    return (datetime.now(UTC) + timedelta(**delta)).strftime(FORMATO)


def hash_token(token):
    return hashlib.sha256((token or '').encode('utf-8')).hexdigest()


def navegador_curto(user_agent):
    """Resumo legível do navegador para a lista de sessões e o aviso de login novo ('Chrome no Windows')."""
    ua = user_agent or ''
    nome = next((n for chave, n in (('Edg/', 'Edge'), ('OPR/', 'Opera'), ('Firefox/', 'Firefox'),
                                    ('SamsungBrowser', 'Samsung Internet'), ('Chrome/', 'Chrome'),
                                    ('Safari/', 'Safari')) if chave in ua), 'Navegador')
    so = next((n for chave, n in (('Android', 'Android'), ('iPhone', 'iPhone'), ('iPad', 'iPad'),
                                  ('Windows', 'Windows'), ('Mac OS', 'Mac'), ('Linux', 'Linux')) if chave in ua), '')
    return (f'{nome} no {so}' if so else nome)[:NAVEGADOR_MAX]


def abrir(conn, usuario, ip, user_agent, mfa):
    """Cria a sessão e devolve o token (vai só no cookie). `mfa`: o código do app autenticador foi confirmado."""
    token = secrets.token_urlsafe(32)
    quando = agora()
    sid = repo.inserir(conn, hash_token(token), usuario['login'], usuario['versao'], quando, _daqui(days=MAX_DIAS),
                       (ip or '')[:45] or None, navegador_curto(user_agent), quando if mfa else None)
    return token, sid


def validar(conn, token, horas_inatividade):
    """Sessão (dict) aberta para este token, já com o último uso atualizado; None se não vale mais."""
    if not token:
        return None
    r = repo.por_token(conn, hash_token(token))
    if r is None or r['encerrada_em']:
        return None
    s = dict(r)
    if s['expira_em'] <= agora() or s['ultimo_uso'] <= ha(minutos=horas_inatividade * 60):
        repo.encerrar(conn, s['id'], agora(), 'sistema', 'expirou')
        return None
    if s['ultimo_uso'] <= ha(minutos=USO_GRAVAR_S / 60):
        s['ultimo_uso'] = agora()
        repo.atualizar(conn, s['id'], {'ultimo_uso': s['ultimo_uso']})
    return s


def encerrar_token(conn, token, por, motivo='sair'):
    """Encerra a sessão deste token (sair, novo login no mesmo navegador). Sem auditoria: é a própria pessoa."""
    r = repo.por_token(conn, hash_token(token)) if token else None
    if r and not r['encerrada_em']:
        repo.encerrar(conn, r['id'], agora(), por or r['login'], motivo)


def encerrar_conta_alterada(conn, sessao_id):
    repo.encerrar(conn, sessao_id, agora(), 'sistema', 'conta_alterada')


def marcar_mfa(conn, sessao_id):
    repo.atualizar(conn, sessao_id, {'mfa_em': agora()})


def marcar_reautenticacao(conn, sessao_id, minutos):
    repo.atualizar(conn, sessao_id, {'reauth_ate': _daqui(minutes=minutos)})


def atualizar_versao(conn, sessao_id, versao):
    """A própria pessoa trocou a senha: esta sessão continua (as outras caem pela versão)."""
    repo.atualizar(conn, sessao_id, {'versao': versao})


def encerrar(conn, ator, sessao_id, motivo='encerrada', login=None):
    """Encerra uma sessão. `login`: só se ela for desse login (a pessoa encerrando as próprias). Auditado quando é
    o administrador encerrando a sessão de outra pessoa ou a pessoa encerrando outro aparelho."""
    travar(conn)
    r = repo.obter(conn, sessao_id)
    if r is None or r['encerrada_em'] or (login is not None and r['login'] != login):
        return False
    repo.encerrar(conn, sessao_id, agora(), ator.usuario, motivo)
    if motivo != 'sair':
        auditar(conn, ator, 'sessao.encerrar', 'usuario', r['login'], None,
                {'sessao': sessao_id, 'ip': r['ip'], 'navegador': r['navegador'], 'motivo': motivo})
    return True


def encerrar_todas(conn, ator, login, motivo, exceto=None):
    n = repo.encerrar_do_login(conn, login, agora(), ator.usuario, motivo, exceto)
    if n and motivo == 'encerrada':
        auditar(conn, ator, 'sessao.encerrar_todas', 'usuario', login, None, {'sessoes': n})
    return n


def ativas(conn, login, horas_inatividade):
    return repo.ativas(conn, login, ha(minutos=horas_inatividade * 60), agora())


def contar_ativas(conn, horas_inatividade):
    return repo.contar_ativas(conn, ha(minutos=horas_inatividade * 60), agora())


def local_novo(conn, login, ip, user_agent, sessao_id, dias=90):
    """Primeira vez deste login com este IP + navegador nos últimos `dias` (sem contar a sessão que acabou de abrir)?"""
    return not repo.ja_usou(conn, login, (ip or '')[:45] or None, navegador_curto(user_agent), ha(dias=dias),
                            sessao_id)


def limpar(conn, dias=90):
    return repo.limpar_antigas(conn, ha(dias=dias))
