"""Entrada do colaborador sem senha: digita `nome.sobrenome`, recebe um código de 6 dígitos no e-mail da empresa.

Mesmo padrão de outro sistema interno:
- só e-mails dos domínios de EMAIL_DOMINIOS (o primeiro completa quem digita só `nome.sobrenome`);
- código vale CODIGO_MINUTOS, aceita TENTATIVAS erros e só o mais novo vale; no banco fica só o HMAC-SHA256
  (chave = SECRET_KEY), nunca o código;
- limites por conta: um pedido a cada INTERVALO_S e PEDIDOS_HORA_EMAIL por hora; por IP: PEDIDOS_HORA_IP por hora
  (no banco: valem entre reinícios e entre as threads do Waitress);
- e-mail que não existe recebe o mesmo tratamento (não revela quem tem conta); a conta nasce no primeiro código certo,
  com o nome tirado do e-mail, que a pessoa confere junto com o setor.
"""
import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta

from ..datas import FORMATO, ler_data
from ..db import travar
from ..db.repositorios import colaboradores as repo
from .auditoria import Ator, auditar

CODIGO_MINUTOS = 10
TENTATIVAS = 5
INTERVALO_S = 60
PEDIDOS_HORA_EMAIL = 6
PEDIDOS_HORA_IP = 30
RE_LOCAL = re.compile(r'^[a-z0-9][a-z0-9._+-]{0,63}$')
RE_DOMINIO = re.compile(r'^(?=.{3,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$')
PARTICULAS = {'da', 'de', 'do', 'das', 'dos', 'e'}


class Erro(Exception):
    """Mensagem para a tela."""


def _txt(dt):
    return dt.astimezone(UTC).strftime(FORMATO)


def _agora(agora):
    return agora or datetime.now(UTC)


def normalizar_email(valor, dominios, externo=False):
    """'nome.sobrenome' ou 'nome.sobrenome@empresa.exemplo' -> e-mail completo em minúsculas.
    externo=True aceita também um e-mail completo de outro domínio (≈1% sem e-mail da empresa): quem entra prova
    que é dono da caixa recebendo o código, e só vê os chamados abertos com aquele e-mail."""
    doms = [d for d in dominios if d]
    if not doms:
        raise Erro('O acesso por código está desligado (EMAIL_DOMINIOS vazio). Fale com o TI.')
    v = (valor or '').strip().lower() if isinstance(valor, str) else ''
    if '@' not in v:
        v = f'{v}@{doms[0]}'
    local, _, dominio = v.rpartition('@')
    valido_local = bool(RE_LOCAL.match(local)) and '..' not in local
    if dominio in doms and valido_local:
        return v
    if externo and valido_local and RE_DOMINIO.match(dominio):
        return v
    if externo:
        raise Erro('O e-mail não parece certo. Confira e tente de novo (ex.: nome@gmail.com).')
    raise Erro(f'Use o seu e-mail da empresa: nome.sobrenome (@{doms[0]}).')
    return v


def nome_do_email(email):
    """carla.dias@... -> Carla Dias; joao.da.silva -> Joao da Silva (a pessoa corrige acentos no 1º acesso)."""
    local = email.split('@')[0]
    partes = [p for p in re.split(r'[._+-]+', re.sub(r'\d+', '', local)) if p]
    nome = ' '.join(p if i and p in PARTICULAS else p.capitalize() for i, p in enumerate(partes))
    return nome[:80] or local[:80]


def _hash(chave, email, codigo):
    return hmac.new(chave.encode('utf-8'), f'{email}:{codigo}'.encode(), hashlib.sha256).hexdigest()


def gerar_codigo(conn, chave, email, ip, agora=None):
    """Novo código (invalida os anteriores). Erro se passou do limite de pedidos ou a conta está bloqueada."""
    agora = _agora(agora)
    travar(conn)
    ultimo = ler_data(repo.ultimo_pedido(conn, email))
    if ultimo:
        espera = (ultimo + timedelta(seconds=INTERVALO_S) - agora).total_seconds()
        if espera > 0:
            raise Erro(f'Aguarde {int(espera) + 1} s para pedir outro código.')
    hora_atras = _txt(agora - timedelta(hours=1))
    if (repo.pedidos_desde(conn, 'email', email, hora_atras) >= PEDIDOS_HORA_EMAIL
            or repo.pedidos_desde(conn, 'ip', ip, hora_atras) >= PEDIDOS_HORA_IP):
        raise Erro('Muitos pedidos de código. Tente de novo daqui a uma hora ou fale com o TI.')
    p = repo.obter(conn, email)
    if p is not None and not p['ativo']:
        raise Erro('Seu acesso ao portal está bloqueado. Fale com o TI.')
    codigo = f'{secrets.randbelow(10 ** 6):06d}'
    repo.novo_codigo(conn, email, _hash(chave, email, codigo), ip, _txt(agora),
                     _txt(agora + timedelta(minutes=CODIGO_MINUTOS)))
    repo.limpar_antigos(conn, _txt(agora - timedelta(days=2)))
    return codigo


VENCIDO, ERRADO, ESGOTADO, CERTO = 'vencido', 'errado', 'esgotado', 'certo'
MENSAGENS = {
    VENCIDO: 'Código vencido ou já usado. Peça um novo.',
    ERRADO: 'Código incorreto. Confira os 6 números do e-mail mais recente.',
    ESGOTADO: 'Código incorreto. As tentativas acabaram: peça um novo.',
}


def conferir_codigo(conn, chave, email, codigo, ip=None, agora=None):
    """-> CERTO (só vale uma vez), ERRADO (gastou uma tentativa), ESGOTADO (era a última) ou VENCIDO.
    Nunca levanta exceção depois de gravar a tentativa: o chamador faz commit e a tentativa fica contada."""
    agora_txt = _txt(_agora(agora))
    codigo = re.sub(r'\D', '', codigo or '')
    travar(conn)
    r = repo.codigo_vigente(conn, email)
    if r is None or r['expira_em'] < agora_txt or r['tentativas'] >= TENTATIVAS:
        return VENCIDO
    if len(codigo) == 6 and hmac.compare_digest(r['hash'], _hash(chave, email, codigo)):
        repo.marcar_usado(conn, r['id'])
        return CERTO
    repo.somar_tentativa(conn, r['id'])
    auditar(conn, Ator(email, 'anonimo', ip), 'colaborador.codigo_errado', 'colaborador', email)
    return ESGOTADO if TENTATIVAS - r['tentativas'] - 1 <= 0 else ERRADO


def tem_codigo_valido(conn, email, agora=None):
    r = repo.codigo_vigente(conn, email)
    return bool(r and r['expira_em'] >= _txt(_agora(agora)) and r['tentativas'] < TENTATIVAS)


def descartar_codigos(conn, email):
    """O e-mail com o código falhou: libera um novo pedido na hora."""
    repo.descartar_pendentes(conn, email)


def entrar(conn, email, ip):
    """Depois do código certo: cria a conta no primeiro acesso, registra o acesso. -> dict do colaborador."""
    p = repo.obter(conn, email)
    if p is None:
        repo.inserir(conn, email, nome_do_email(email))
        auditar(conn, Ator(email, 'colaborador', ip), 'colaborador.criar', 'colaborador', email,
                None, {'email': email})
    repo.atualizar(conn, email, {'ultimo_acesso': _txt(_agora(None))})
    auditar(conn, Ator(email, 'colaborador', ip), 'colaborador.entrar', 'colaborador', email)
    return publico(repo.obter(conn, email))


def publico(r):
    """Linha do banco -> dict usado na sessão, nas permissões e nos templates."""
    if r is None:
        return None
    d = dict(r)
    d.update(papel='colaborador', login=d['email'], ativo=bool(d['ativo']), confirmado=bool(d['confirmado']),
             notif_email=bool(d['notif_email']), notif_wpp=bool(d['notif_wpp']))
    return d


def obter(conn, email):
    return publico(repo.obter(conn, email))


def salvar_perfil(conn, ator, email, nome, setor, notif_email=None, notif_wpp=None, telefone=None):
    """Nome e setor (1º acesso e Preferências) e preferências de aviso. Auditado."""
    nome = ' '.join((nome or '').split())[:80]
    setor = ' '.join((setor or '').split())[:60] or None
    if len(nome) < 3:
        raise Erro('Escreva seu nome como os colegas te conhecem (nome e sobrenome).')
    telefone = re.sub(r'\D', '', telefone or '')[:13] or None
    if notif_wpp and not telefone:
        raise Erro('Para receber pelo WhatsApp, informe o celular com DDD.')
    if telefone and len(telefone) < 10:
        raise Erro('O celular precisa de DDD + número (ex.: 11 91234-5678).')
    antes = repo.obter(conn, email)
    campos = {'nome': nome, 'setor': setor, 'confirmado': 1}
    if notif_email is not None:
        campos['notif_email'] = 1 if notif_email else 0
    if notif_wpp is not None:
        campos.update(notif_wpp=1 if notif_wpp else 0, telefone=telefone)
    repo.atualizar(conn, email, campos)
    depois = repo.obter(conn, email)
    chaves = ['nome', 'setor', 'notif_email', 'notif_wpp', 'telefone']
    a = {k: antes[k] for k in chaves if antes[k] != depois[k]}
    if a:
        auditar(conn, ator, 'colaborador.perfil', 'colaborador', email, a, {k: depois[k] for k in a})
    return publico(depois)


def sair_de_todos(conn, ator, email):
    repo.nova_versao(conn, email)
    auditar(conn, ator, 'colaborador.sair_todos', 'colaborador', email)
    return obter(conn, email)
