"""API do agente das máquinas: /api/agente/v1/... (contrato em docs/api-agente.yaml).

Sem sessão nem CSRF: quem prova a identidade é a assinatura Ed25519 de cada pedido (servicos/agente.autenticar).
Toda resposta JSON sai assinada com a chave do servidor (cabeçalho X-Servidor-Assinatura), presa ao nonce do pedido.
AGENTE_MODO=desligado responde 503 (o agente espera e tenta mais tarde).
"""
import json
import logging
import os

from flask import Blueprint, Response, abort, request, send_file

from ...db.repositorios import agente as repo
from ...seguranca import assinatura as ass
from ...seguranca.csrf import isento_csrf
from ...seguranca.permissoes import publica
from ...seguranca.sessao import ext, ip
from ...servicos import acoes, agente, agente_versoes

log = logging.getLogger(__name__)
bp = Blueprint('agente_api', __name__, url_prefix='/api/agente/v1')

# (máximo, janela em segundos) por dispositivo; registro por IP
LIMITES = {'vida': (6, 60), 'inventario': (8, 3600), 'comandos': (12, 60), 'estado': (40, 60),
           'atualizacao': (4, 3600), 'registrar': (10, 3600), 'falha': (60, 60)}
LIMITE_ESTADO = 4 * 1024 * 1024 + 64 * 1024  # pacote de diagnóstico (3 MB) em base64 + o resto


def _privada():
    e = ext()
    privada = getattr(e, 'agente_chave', None)
    if privada is None:  # carrega uma vez por processo (a chave não muda com o app no ar)
        with e.banco.conexao() as conn:
            privada, _, _ = agente.chave_servidor(conn, e.config)
        e.agente_chave = privada
    return privada


def _acoes(conn, disp):
    """Fase 06: o agente fica sabendo da chave geral (desligada = recusa qualquer ação) e se há ação na fila."""
    cfg = ext().config
    return {'ligadas': acoes.ligadas_para(conn, cfg), 'pendentes': acoes.pendentes(conn, disp, cfg)}


def _responder(dados, status=200, retry_after=None):
    corpo = json.dumps(dados, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    privada = _privada()
    texto = ass.texto_resposta(status, request.path, request.headers.get('X-Agente-Nonce', ''), corpo)
    resp = Response(corpo, status=status, mimetype='application/json')
    resp.headers['X-Servidor-Assinatura'] = ass.assinar(privada, texto)
    if retry_after:
        resp.headers['Retry-After'] = str(retry_after)
    return resp


def _erro(erro):
    if erro.status in (401, 409):
        log.warning('Agente recusado (%s) de %s em %s', erro.codigo, ip(), request.path)
    return _responder({'erro': erro.codigo, 'mensagem': erro.mensagem}, erro.status,
                      retry_after={'revogado': 24 * 3600, 'desligado': 3600, 'limite': 120}.get(erro.codigo))


def _corpo(limite):
    tamanho = request.content_length
    if tamanho is None and request.method == 'POST':
        raise agente.Erro(411, 'tamanho', 'Envie Content-Length.')
    if tamanho and tamanho > limite:
        raise agente.Erro(413, 'tamanho', f'Corpo maior que {limite // 1024} KB.')
    corpo = request.get_data(cache=False) if tamanho else b''
    if len(corpo) > limite:
        raise agente.Erro(413, 'tamanho', f'Corpo maior que {limite // 1024} KB.')
    return corpo


def _permitir(chave, tipo):
    maximo, janela = LIMITES[tipo]
    if not ext().limitador.permitir(f'agente:{tipo}:{chave}', maximo, janela):
        raise agente.Erro(429, 'limite', 'Muitos pedidos. Espere um pouco.')


def _ligado():
    if ext().config.agente_modo == 'desligado':
        raise agente.Erro(503, 'desligado', 'O agente está desligado neste servidor (AGENTE_MODO).')


def _assinado(tipo, limite):
    """Pedido de dispositivo já registrado: confere limite, tamanho e assinatura. -> (disp, corpo)"""
    _ligado()
    corpo = _corpo(limite)
    e = ext()
    with e.banco.conexao() as conn:
        try:
            disp = agente.autenticar(conn, request.method, request.path, request.headers, corpo)
        except agente.Erro as erro:
            if erro.status == 401:
                _permitir(ip(), 'falha')
            raise
    _permitir(disp['id'], tipo)
    return disp, corpo


@bp.post('/registrar')
@publica
@isento_csrf
def registrar():
    try:
        _ligado()
        _permitir(ip(), 'registrar')
        corpo = _corpo(agente.LIMITE_REGISTRO)
        with ext().banco.conexao() as conn:
            did, hostname = agente.registrar(conn, request.path, request.headers, corpo, ip())
            cfg = agente.config_agente(conn)
            atual = repo.dispositivo(conn, did)
            resposta = {**agente.resposta_config(conn, atual, cfg), 'acoes': _acoes(conn, atual)}
    except agente.Erro as erro:
        return _erro(erro)
    log.info('Agente registrado: %s (%s) de %s', hostname, did, ip())
    return _responder({'id': did, **resposta}, 201)


@bp.post('/vida')
@publica
@isento_csrf
def vida():
    try:
        disp, corpo = _assinado('vida', agente.LIMITE_VIDA)
        dados = agente.ler_json(corpo)
        with ext().banco.conexao() as conn:
            agente.receber_vida(conn, disp, dados, ip())
            atual = repo.dispositivo(conn, disp['id'])
            resposta = {**agente.resposta_config(conn, atual, agente.config_agente(conn)), 'acoes': _acoes(conn, atual)}
    except agente.Erro as erro:
        return _erro(erro)
    return _responder({'ok': True, **resposta})


@bp.post('/inventario')
@publica
@isento_csrf
def inventario():
    try:
        disp, corpo = _assinado('inventario', agente.LIMITE_INVENTARIO)
        dados = agente.ler_json(corpo)
        with ext().banco.conexao() as conn:
            cfg = agente.config_agente(conn)
            agente.receber_inventario(conn, disp, dados, ip(), cfg)
            atual = repo.dispositivo(conn, disp['id'])
            resposta = {**agente.resposta_config(conn, atual, cfg), 'acoes': _acoes(conn, atual)}
    except agente.Erro as erro:
        return _erro(erro)
    return _responder({'ok': True, **resposta})


@bp.get('/comandos')
@publica
def comandos():
    """Fase 06: ações da fila desta máquina, cada uma assinada agora pela chave do servidor (validade curta, id único).
    Chave geral desligada: lista vazia e `acoes_ligadas: false` (o agente passa a recusar qualquer ação)."""
    try:
        disp, _ = _assinado('comandos', 0)
        e = ext()
        with e.banco.conexao() as conn:
            lista = acoes.entregar(conn, disp, e.config, _privada(), ip())
            ligadas = acoes.ligadas_para(conn, e.config)
    except agente.Erro as erro:
        return _erro(erro)
    if lista:
        log.info('Ações entregues a %s: %s', disp['hostname'], ', '.join(c['comando']['acao'] for c in lista))
    return _responder({'acoes_ligadas': ligadas, 'comandos': lista})


@bp.post('/comandos/<comando_id>/estado')
@publica
@isento_csrf
def comando_estado(comando_id):
    """Fase 06: o agente conta o que aconteceu (executando, adiada, aplicado pelo IP novo, concluída, falhou,
    recusada, revertida). O pedido é assinado como os outros; o comando tem de ser desta máquina."""
    try:
        disp, corpo = _assinado('estado', LIMITE_ESTADO)
        dados = agente.ler_json(corpo)
        e = ext()
        with e.banco.conexao() as conn:
            resposta = acoes.receber_estado(conn, disp, comando_id, dados, ip(), e.config)
    except agente.Erro as erro:
        return _erro(erro)
    except acoes.ErroAgente as erro:
        if erro.status == 409:
            log.warning('Estado de ação recusado (%s) de %s: %s', erro.codigo, disp['hostname'], erro.mensagem)
        return _responder({'erro': erro.codigo, 'mensagem': erro.mensagem}, erro.status)
    return _responder(resposta)


@bp.get('/atualizacao/<versao>')
@publica
def atualizacao(versao):
    """Pacote da versão alvo. A integridade vem da assinatura de publicação (conferida pelo agente), não desta
    resposta; mesmo assim só dispositivos registrados baixam."""
    try:
        _assinado('atualizacao', 0)
    except agente.Erro as erro:
        return _erro(erro)
    e = ext()
    with e.banco.conexao() as conn:
        v = repo.versao_alvo(conn)
    if v is None or v['versao'] != versao:
        abort(404)
    arquivo = agente_versoes.caminho(e.config.upload_folder, v)
    if not os.path.isfile(arquivo):
        abort(404)
    return send_file(arquivo, mimetype='application/zip', as_attachment=True, download_name=v['arquivo'])
