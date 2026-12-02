"""Bloqueio progressivo de login (senha e código do app autenticador), por conta e por IP, guardado no banco
(vale entre reinícios e entre instâncias que usam o mesmo banco).

- Por conta (o login DIGITADO, exista ou não: a mensagem não revela quem existe): a partir da 5ª falha seguida,
  espera 1 min, depois 2, 4, 8, até 15 min por falha. Teto baixo de propósito: alguém na rede poderia bloquear o
  administrador de propósito; com 15 min, o estrago é pequeno e a força bruta continua inviável.
- Por IP: a partir da 20ª falha, 1 min, 2, 4... até 60 min. Login certo não zera o IP (senão bastaria ter uma conta
  para continuar tentando nas outras); zera sozinho depois de 24 h sem falhas.
- Enquanto bloqueado, a senha nem é conferida.
"""
from datetime import UTC, datetime, timedelta

from ..datas import FORMATO, agora, ha, ler_data
from ..db import travar
from ..db.repositorios import sessoes as repo
from .auditoria import auditar

REGRAS = {'conta': (5, 15), 'ip': (20, 60)}  # (falhas antes de bloquear, teto em minutos)
ESQUECE_H = 24


def chave_conta(login):
    return 'conta:' + ((login or '').strip().lower()[:60] or '?')


def chave_ip(ip):
    return 'ip:' + ((ip or '?')[:45])


def segundos_restantes(conn, *chaves):
    """Maior espera entre as chaves (0 = liberado)."""
    maior = 0
    agora_dt = datetime.now(UTC)
    for chave in chaves:
        r = repo.bloqueio(conn, chave)
        ate = ler_data(r['bloqueado_ate']) if r else None
        if ate and ate > agora_dt:
            maior = max(maior, int((ate - agora_dt).total_seconds()) + 1)
    return maior


def registrar_falha(conn, chave):
    """Conta uma falha; devolve os minutos de bloqueio que começaram agora (0 se ainda não bloqueou)."""
    travar(conn)
    limite, teto = REGRAS[chave.split(':', 1)[0]]
    r = repo.bloqueio(conn, chave)
    falhas = 1 if r is None or (r['ultima_falha'] or '') < ha(minutos=ESQUECE_H * 60) else r['falhas'] + 1
    minutos = 0
    if falhas >= limite:
        minutos = min(teto, 2 ** (falhas - limite))
    ate = (datetime.now(UTC) + timedelta(minutes=minutos)).strftime(FORMATO) if minutos else None
    repo.salvar_bloqueio(conn, chave, falhas, agora(), ate)
    return minutos


def registrar_sucesso(conn, login):
    repo.apagar_bloqueio(conn, chave_conta(login))


def liberar_conta(conn, ator, login):
    """Administrador desbloqueia o login de alguém (tela Equipe). Auditado."""
    repo.apagar_bloqueio(conn, chave_conta(login))
    auditar(conn, ator, 'seguranca.desbloquear', 'usuario', (login or '')[:60])


def esperar_texto(segundos):
    minutos = max(1, round(segundos / 60))
    return f'{minutos} minuto' if minutos == 1 else f'{minutos} minutos'


def limpar(conn):
    return repo.limpar_bloqueios(conn, ha(minutos=ESQUECE_H * 60))
