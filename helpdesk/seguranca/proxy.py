"""Proxy reverso (HTTPS interno, fase 04): só confia nos cabeçalhos X-Forwarded-* quando a conexão vem do próprio
proxy (PROXY_IPS, padrão 127.0.0.1 e ::1).

O ProxyFix do Werkzeug sozinho confia em qualquer um: se o app continuar respondendo direto na rede (porta HTTP, para
as etiquetas http), alguém poderia mandar X-Forwarded-For falso e escapar do bloqueio por IP, ou X-Forwarded-Proto
https e parecer conexão segura. Aqui, quem não é o proxy tem esses cabeçalhos ignorados.

O Waitress (3.x) também apaga os X-Forwarded-* de quem não for declarado proxy confiável, ANTES do app: sem
`opcoes_waitress` o app nunca via o https do Caddy e redirecionava para https de novo (loop, 11/11/2026). Com elas o
próprio Waitress aplica os cabeçalhos (esquema e IP real) só para conexões vindas do proxy.
"""
from werkzeug.middleware.proxy_fix import ProxyFix

CABECALHOS = ('HTTP_X_FORWARDED_FOR', 'HTTP_X_FORWARDED_PROTO', 'HTTP_X_FORWARDED_HOST', 'HTTP_X_FORWARDED_PORT',
              'HTTP_X_FORWARDED_PREFIX', 'HTTP_FORWARDED')


def instalar(app, saltos, ips):
    direto = app.wsgi_app
    via_proxy = ProxyFix(direto, x_for=saltos, x_proto=saltos)
    confiaveis = frozenset(ips)

    def wsgi(environ, start_response):
        if environ.get('REMOTE_ADDR') in confiaveis:
            return via_proxy(environ, start_response)
        for chave in CABECALHOS:
            environ.pop(chave, None)
        return direto(environ, start_response)

    app.wsgi_app = wsgi


def opcoes_waitress(cfg):
    """Argumentos extras do `waitress.serve` quando há proxy reverso (PROXY_CONFIAVEL). Sem proxy: nenhum."""
    if not cfg.proxy_confiavel:
        return {}
    return {'trusted_proxy': cfg.proxy_ips[0], 'trusted_proxy_count': cfg.proxy_confiavel,
            'trusted_proxy_headers': {'x-forwarded-for', 'x-forwarded-proto'}, 'clear_untrusted_proxy_headers': True}
