"""Cabeçalhos de segurança de todas as respostas e o HTTPS interno (fase 04, docs/decisoes/0006-https-interno.md).

HTTPS: com HTTPS_URL definido, requisição que chegou em http é redirecionada (308: POST continua POST) para o mesmo
caminho em HTTPS_URL — menos /e/<código> e /static quando HTTPS_EXCETO_ETIQUETAS=1 (padrão), porque as etiquetas
já impressas e as tags NFC apontam para http:// e o celular do colaborador pode não confiar no certificado interno.
HSTS (HSTS_SEGUNDOS) só sai em resposta https e só deve ser ligado depois de validar o certificado nos aparelhos:
o navegador passa a recusar http, inclusive o das etiquetas.
A API do agente das máquinas (/api/agente/) NUNCA é redirecionada: as máquinas não confiam na CA interna e não seguem
redirecionamento; a integridade ali vem das assinaturas Ed25519 de cada pedido e resposta (ADR 0012).
"""
from flask import current_app, redirect, request

CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
LIVRES_DE_HTTPS = ('/e/', '/static/')
# agente: assinado, não segue redirecionamento nem conhece a CA interna; /saude: health do painel (GET local, só números)
SEMPRE_HTTP_OK = ('/api/agente/', '/saude')


def _cfg():
    return current_app.extensions['helpdesk'].config


def forcar_https():
    cfg = _cfg()
    if not cfg.https_url or request.is_secure or request.path.startswith(SEMPRE_HTTP_OK):
        return None
    if cfg.https_exceto_etiquetas and request.path.startswith(LIVRES_DE_HTTPS):
        return None
    destino = cfg.https_url + request.full_path.rstrip('?')  # host fixo da configuração: nada vem do cabeçalho Host
    return redirect(destino, code=308)


def cabecalhos(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    resp.headers.setdefault('Content-Security-Policy', CSP)
    resp.headers.setdefault('Permissions-Policy', 'camera=(self), microphone=(), geolocation=(), payment=()')
    if request.endpoint not in ('static',):
        resp.headers.setdefault('Cache-Control', 'no-store')
    segundos = _cfg().hsts_segundos
    if segundos and request.is_secure:
        resp.headers.setdefault('Strict-Transport-Security', f'max-age={segundos}')
    return resp


def registrar(app):
    app.before_request(forcar_https)
    app.after_request(cabecalhos)
