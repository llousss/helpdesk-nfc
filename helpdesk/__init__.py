"""HelpDesk do TI de uma transportadora (Flask + Waitress + SQLite).

`create_app(config)` monta o app; importar o pacote não lê ambiente, não abre banco nem cria pastas.
Camadas (docs/arquitetura.md): web (blueprints finos) -> servicos (regras, auditoria) -> db (repositórios SQL).
"""
import logging
import os
from datetime import timedelta
from types import SimpleNamespace

from flask import Flask

log = logging.getLogger('helpdesk')


def create_app(config=None, migrar=True):
    """Cria o app. `config`: helpdesk.config.Config (padrão: lida do ambiente/.env). `migrar`: aplica as migrações
    pendentes do banco ao subir (com backup)."""
    from . import web
    from .config import Config
    from .db import Banco
    from .db.migrador import migrar as migrar_banco
    from .seguranca import cabecalhos, csrf
    from .seguranca.limitador import Limitador
    from .servicos.notificacoes import Correio

    cfg = config or Config.do_ambiente()
    app = Flask(__name__)
    app.secret_key = cfg.secret_key
    app.config.update(
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=cfg.cookie_seguro,
        # O cookie dura o maior dos dois prazos; cada área confere o próprio prazo dentro da sessão (seguranca/sessao.py):
        # TI expira em SESSAO_HORAS (técnico que entrou pelo celular não fica logado indefinidamente) e o colaborador
        # em COLAB_SESSAO_DIAS (sessão longa no celular).
        PERMANENT_SESSION_LIFETIME=max(timedelta(hours=cfg.sessao_horas), timedelta(days=cfg.colab_sessao_dias)),
        # Limite por envio (vídeos do formulário normal); o anexo enche o disco do servidor
        MAX_CONTENT_LENGTH=cfg.max_upload_mb * 1024 * 1024,
        UPLOAD_FOLDER=cfg.upload_folder,
    )
    if cfg.proxy_confiavel:  # HTTPS interno com proxy reverso (fase 04): IP e esquema reais vêm do proxy
        from .seguranca import proxy
        proxy.instalar(app, cfg.proxy_confiavel, cfg.proxy_ips)  # só quando a conexão vem do proxy (PROXY_IPS)

    banco = Banco(cfg.db_path)
    app.extensions['helpdesk'] = SimpleNamespace(
        config=cfg, banco=banco, correio=Correio(cfg, banco), limitador=Limitador())

    from .observabilidade import instalar as instalar_anel_de_log
    instalar_anel_de_log()  # erros recentes da tela Saúde do sistema
    cabecalhos.registrar(app)  # antes do CSRF: http vira https antes de qualquer outra checagem
    csrf.registrar(app)
    web.registrar(app)
    from .seguranca.permissoes import rotas_sem_permissao
    faltando = rotas_sem_permissao(app)
    if faltando:  # negar por padrão: rota sem permissão declarada não sobe
        raise RuntimeError(f'Rotas sem permissão declarada (@exige/@publica): {", ".join(faltando)}')

    if migrar:
        os.makedirs(cfg.upload_folder, exist_ok=True)
        feito, backup = migrar_banco(cfg.db_path, cfg.backup_folder)
        if feito:
            log.info('Migração do banco: %s%s', ', '.join(feito), f' (backup: {backup})' if backup else '')
    return app


def registrar_inicio(app):
    """Linhas de log da subida (arquivos de configuração usados, nunca os valores)."""
    cfg = app.extensions['helpdesk'].config
    log.info('Configuração: %s', ', '.join(cfg.arquivos_env) or 'nenhum arquivo .env (só variáveis do processo)')
    log.info('Banco: %s | uploads: %s | etiquetas: %s/e/... | e-mail: %s | WhatsApp: %s | caixa de entrada: %s | '
             'agente: %s', cfg.db_path, cfg.upload_folder, cfg.url_etiquetas, cfg.email_modo, cfg.wpp_modo,
             cfg.email_entrada_modo, cfg.agente_modo)
    for aviso in cfg.avisos():
        log.warning(aviso)
    from .servicos.etiquetas import segno
    if segno is None:
        log.warning('Biblioteca segno não instalada: as etiquetas saem sem QR Code (pip install segno).')
