"""CSRF: token por sessão em todo POST, menos nos formulários públicos marcados com @isento_csrf
(abrir chamado, etiqueta, +1 e login: não há sessão de TI para proteger)."""
import hmac
import secrets

from flask import abort, current_app, request, session


def iguais(a, b):
    """Comparação em tempo constante que aceita acentos (compare_digest com str só aceita ASCII)."""
    return hmac.compare_digest((a or '').encode('utf-8'), (b or '').encode('utf-8'))


def csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_urlsafe(32)
    return session['_csrf']


def isento_csrf(view):
    view.isento_csrf = True
    return view


def verificar_csrf():
    if request.method != 'POST':
        return
    view = current_app.view_functions.get(request.endpoint)
    if view is not None and getattr(view, 'isento_csrf', False):
        return
    enviado = request.form.get('_csrf', '')
    if not session.get('_csrf') or not iguais(enviado, session['_csrf']):
        abort(400, 'A página expirou. Volte, recarregue e tente de novo.')


def registrar(app):
    app.before_request(verificar_csrf)
