"""App autenticador (TOTP) das contas do TI e códigos de recuperação (fase 04).

- Administrador: obrigatório (sem TOTP, o login só abre o cadastro do app). Técnico: conforme a configuração
  "Segurança" (padrão: opcional).
- Cadastro: segredo novo fica em `totp_pendente` até a pessoa digitar um código certo; aí vira `totp_segredo`, o
  passo usado fica em `totp_ultimo_passo` (não vale de novo) e saem 10 códigos de recuperação, mostrados UMA vez
  (no banco, só o SHA-256: são aleatórios de 50 bits, não precisam de hash lento).
- Login/reautenticação: código do app (janela de ±30 s, sem reuso) ou um código de recuperação (vale uma vez).
- Perdeu o celular e os códigos: outro administrador redefine (com reautenticação) ou, sem nenhum, a linha de
  comando no servidor (`python usuarios.py redefinir-2fa <login>`).

Limite aceito (docs/seguranca.md): o segredo fica no banco em texto. Quem lê o banco já tem o resto (hashes de senha,
sessões); a proteção é o acesso ao servidor/backup.
"""
import hashlib
import secrets

from ..datas import agora
from ..db import travar
from ..db.repositorios import usuarios as repo
from ..seguranca import totp
from .auditoria import auditar

QTD_CODIGOS = 10
ALFABETO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # sem 0/O, 1/I


class Erro(Exception):
    """Mensagem para a tela."""


def exigido(conn, usuario):
    """A conta precisa de TOTP para usar a área do TI?"""
    perfil = (usuario or {}).get('perfil')
    if perfil == 'admin':
        return True
    if perfil == 'tecnico':
        from .configuracoes import obter
        return bool(obter(conn, 'seguranca').get('totp_tecnico_obrigatorio'))
    return False


def ativo(conn, login):
    r = repo.obter(conn, login)
    return bool(r and r['totp_segredo'])


def _hash_codigo(texto):
    t = ''.join(ch for ch in (texto or '').upper() if ch.isalnum())
    return hashlib.sha256(('hd-rec:' + t).encode('ascii', 'ignore')).hexdigest() if len(t) == 10 else None


def _novos_codigos(conn, login):
    codigos = [''.join(secrets.choice(ALFABETO) for _ in range(10)) for _ in range(QTD_CODIGOS)]
    repo.trocar_codigos(conn, login, [_hash_codigo(c) for c in codigos], agora())
    return [f'{c[:5]}-{c[5:]}' for c in codigos]


def iniciar_cadastro(conn, login):
    """Segredo novo (pendente) para mostrar no QR. Chamar de novo gera outro (o anterior deixa de valer)."""
    segredo = totp.novo_segredo()
    repo.atualizar(conn, login, {'totp_pendente': segredo})
    return segredo


def pendente(conn, login):
    r = repo.obter(conn, login)
    return r['totp_pendente'] if r else None


def confirmar_cadastro(conn, ator, login, codigo):
    """Confere o código do app contra o segredo pendente; ativa e devolve os códigos de recuperação.
    Incrementa a `versao` da conta: as sessões abertas antes (só com a senha) caem; a rota atualiza a sessão atual."""
    travar(conn)
    r = repo.obter(conn, login)
    if r is None or not r['totp_pendente']:
        raise Erro('O cadastro expirou. Leia o QR Code de novo.')
    passo = totp.verificar(r['totp_pendente'], codigo, 0)
    if passo is None:
        raise Erro('Código não confere. Confira se o relógio do celular está certo e digite o código que aparece agora.')
    quando = agora()
    trocou = bool(r['totp_segredo'])
    repo.atualizar(conn, login, {'totp_segredo': r['totp_pendente'], 'totp_pendente': None, 'totp_ativado_em': quando,
                                 'totp_ultimo_passo': passo, 'alterado_em': quando, 'versao': None})
    codigos = _novos_codigos(conn, login)
    auditar(conn, ator, 'seguranca.totp_ativar', 'usuario', login, {'totp': trocou}, {'totp': True, 'trocou_app': trocou})
    return codigos


def verificar(conn, ator, login, texto):
    """Código do app ou de recuperação. True/False; audita o uso de código de recuperação. Chamar com o bloqueio
    progressivo já conferido (a força bruta dos 6 dígitos é barrada lá)."""
    travar(conn)
    r = repo.obter(conn, login)
    if r is None or not r['totp_segredo']:
        return False
    passo = totp.verificar(r['totp_segredo'], texto, r['totp_ultimo_passo'])
    if passo is not None:
        repo.atualizar(conn, login, {'totp_ultimo_passo': passo})
        return True
    h = _hash_codigo(texto)
    if h and repo.usar_codigo(conn, login, h, agora()):
        auditar(conn, ator, 'seguranca.codigo_recuperacao', 'usuario', login, None,
                {'restantes': repo.codigos_restantes(conn, login)})
        return True
    return False


def codigos_restantes(conn, login):
    return repo.codigos_restantes(conn, login)


def gerar_novos_codigos(conn, ator, login):
    """A própria pessoa (reautenticada) gera códigos novos; os antigos deixam de valer."""
    travar(conn)
    if not ativo(conn, login):
        raise Erro('Ative o app autenticador primeiro.')
    codigos = _novos_codigos(conn, login)
    auditar(conn, ator, 'seguranca.codigos_novos', 'usuario', login)
    return codigos


def desativar(conn, ator, login, motivo):
    """Tira o TOTP da conta (redefinição pelo administrador, ou a própria pessoa quando não é obrigatório).
    Encerra as sessões (versao). `motivo` vai para a auditoria."""
    travar(conn)
    r = repo.obter(conn, login)
    if r is None:
        raise Erro('Usuário não encontrado.')
    if not r['totp_segredo'] and not r['totp_pendente']:
        return False
    repo.atualizar(conn, login, {'totp_segredo': None, 'totp_pendente': None, 'totp_ativado_em': None,
                                 'totp_ultimo_passo': 0, 'versao': None, 'alterado_em': agora()})
    repo.apagar_codigos(conn, login)
    auditar(conn, ator, 'seguranca.totp_redefinir', 'usuario', login, {'totp': True},
            {'totp': False, 'motivo': (motivo or '')[:200]})
    return True
