"""Cartaz A4 para os setores (fase 08): como abrir chamado pelo QR, celular ou PC e o que esperar."""
import re

from flask import render_template, request

from ...db.repositorios import console as repo_console
from ...seguranca.permissoes import exige
from ...seguranca.sessao import ext
from ...servicos import etiquetas, sla
from . import bp

LIMITE_SETOR = 40
LIMITE_CONTATO = 60
TAMANHOS_QR = {'m': 'médio', 'g': 'grande'}
_DIAS = ('seg.', 'ter.', 'qua.', 'qui.', 'sex.', 'sáb.', 'dom.')
_CONTROLE = re.compile(r'[\x00-\x1f\x7f]')


def _texto(valor, limite):
    """Texto livre curto da query string: sem caracteres de controle, espaços juntados, cortado no limite.
    O escape de HTML fica com o Jinja (autoescape)."""
    valor = ' '.join(_CONTROLE.sub(' ', valor or '').split())
    return valor[:limite].strip()


def horas_uteis(minutos):
    """240 -> '4 horas úteis'; 60 -> '1 hora útil'; 90 -> '1 h 30 min úteis'; 45 -> '45 minutos úteis'."""
    minutos = int(minutos)
    if minutos < 60:
        return f'{minutos} minutos úteis'
    h, m = divmod(minutos, 60)
    if m:
        return f'{h} h {m:02d} min úteis'
    return '1 hora útil' if h == 1 else f'{h} horas úteis'


def _dias_txt(dias):
    dias = sorted({int(d) for d in dias if 0 <= int(d) <= 6})
    if not dias:
        return ''
    if len(dias) > 2 and dias == list(range(dias[0], dias[-1] + 1)):
        return f'{_DIAS[dias[0]]} a {_DIAS[dias[-1]]}'
    nomes = [_DIAS[d] for d in dias]
    return nomes[0] if len(nomes) == 1 else ', '.join(nomes[:-1]) + ' e ' + nomes[-1]


def _prazos(conn):
    """(primeira resposta, horário de atendimento) lidos da configuração; None no que não der para ler."""
    resposta = expediente = None
    try:
        pol = sla.politica(repo_console.politicas(conn), 'normal', '')
        if pol and int(pol['resposta_min']) > 0:
            resposta = horas_uteis(pol['resposta_min'])
    except (KeyError, TypeError, ValueError):
        resposta = None
    try:
        from ...servicos import configuracoes
        cfg = configuracoes.obter(conn, 'expediente')
        dias = _dias_txt(cfg.get('dias') or ())
        if dias and cfg.get('inicio') and cfg.get('fim'):
            expediente = f"atendimento {dias}, {cfg['inicio']} às {cfg['fim']}"
    except Exception:  # noqa: BLE001 (o cartaz sai com texto genérico se a configuração não der para ler)
        expediente = None
    return resposta, expediente


@bp.get('/admin/cartaz')
@exige('etiqueta.imprimir')
def cartaz():
    setor = _texto(request.args.get('setor'), LIMITE_SETOR)
    contato = _texto(request.args.get('contato'), LIMITE_CONTATO)
    tamanho = request.args.get('tamanho') if request.args.get('tamanho') in TAMANHOS_QR else 'g'
    e = ext()
    base = e.config.url_etiquetas
    with e.banco.conexao() as conn:
        resposta, expediente = _prazos(conn)
    endereco = re.sub(r'^https?://', '', base).rstrip('/')
    return render_template('cartaz.html', setor=setor, contato=contato, tamanho=tamanho, tamanhos=TAMANHOS_QR,
                           url_portal_cartaz=base, endereco=endereco, qr_portal=etiquetas.qr_url(base),
                           prazo_resposta=resposta, expediente=expediente,
                           limite_setor=LIMITE_SETOR, limite_contato=LIMITE_CONTATO)
