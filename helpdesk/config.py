"""Configuração do HelpDesk: um único lugar que lê o ambiente (via configuracao.py) e valida.

Ordem (configuracao.carregar): variável do processo > .env da pasta do sistema > empresa.env comum.
Nada aqui lê o ambiente na importação: `Config.do_ambiente()` é chamado pelo create_app (ou pelos scripts).
"""
import logging
import os
import secrets
from dataclasses import dataclass, field, replace

log = logging.getLogger(__name__)

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # pasta do sistema (app.py, .env)

MODOS_EMAIL = ('smtp', 'log', 'desligado')
MODOS_WPP = ('desligado', 'log', 'enviar')  # WhatsApp (fase 07); teste sempre 'log'
MODOS_ENTRADA = ('desligado', 'log', 'ler')  # leitura da caixa de e-mail (fase 07): começa desligada
MODOS_AGENTE = ('desligado', 'simulacao', 'real')  # agente das máquinas chega nas fases 05/06


class ConfigErro(ValueError):
    """Configuração inválida: o app não sobe (melhor do que subir fazendo a coisa errada)."""


def _bool(valor, padrao=False):
    if valor is None or not str(valor).strip():
        return padrao
    return str(valor).strip().lower() in ('1', 'sim', 's', 'true', 'yes', 'on')


def _modo(env, chave, opcoes, padrao):
    valor = (env.get(chave) or padrao).strip().lower()
    if valor not in opcoes:
        raise ConfigErro(f'{chave}={valor!r} inválido: use {", ".join(opcoes)}.')
    return valor


def _inteiro(env, chave, padrao, minimo=None, maximo=None):
    bruto = (env.get(chave) or '').strip()
    if not bruto:
        return padrao
    try:
        n = int(bruto)
    except ValueError:
        raise ConfigErro(f'{chave}={bruto!r} não é um número.') from None
    if (minimo is not None and n < minimo) or (maximo is not None and n > maximo):
        raise ConfigErro(f'{chave}={n} fora da faixa permitida ({minimo}–{maximo}).')
    return n


@dataclass(frozen=True)
class Config:
    db_path: str
    upload_folder: str
    backup_folder: str
    secret_key: str
    url_etiquetas: str = 'http://localhost:8000'
    porta: int = 8000
    admin_user: str = 'admin'
    admin_senha: str | None = None
    # E-mail
    email_modo: str = 'smtp'
    email_host: str = 'smtp.gmail.com'
    email_porta: int = 587
    email_usuario: str = 'responsavel.ti@empresa.exemplo'
    email_senha: str | None = None
    email_admin: str = 'responsavel.ti@empresa.exemplo'
    email_dominios: frozenset = frozenset({'empresa.exemplo'})
    email_dominios_ordem: tuple = ('empresa.exemplo',)  # mesma lista, na ordem do .env (o 1º completa nome.sobrenome)
    url_painel: str = 'http://suporte.empresa.exemplo'
    # Integrações futuras (só o modo, para o teste nunca disparar nada)
    wpp_modo: str = 'desligado'
    agente_modo: str = 'desligado'
    # Fase 07: WhatsApp pelo wpp-gateway (token próprio do HelpDesk; só a rota de avisos do HelpDesk)
    wpp_gateway_url: str = 'http://127.0.0.1:8091'
    wpp_helpdesk_token: str = ''
    wpp_template: str = 'helpdesk_atualizacao'
    # Fase 07: respostas por e-mail e abertura por e-mail (caixa dedicada lida por IMAP). desligado | log | ler
    email_entrada_modo: str = 'desligado'
    imap_host: str = 'imap.gmail.com'
    imap_porta: int = 993
    imap_usuario: str = ''
    imap_senha: str | None = None
    imap_pasta: str = 'INBOX'
    email_abre_chamado: bool = False  # mensagem nova (sem token) na caixa abre chamado
    email_entrada_authserv: str = 'mx.google.com'  # quem carimba o Authentication-Results na caixa (Gmail)
    resumo_hora: str = '07:30'  # resumo diário do TI (quem ligou nas preferências)
    # Agente (fase 05): privada do servidor (base64; vazio = gerada e guardada no banco) e pública da chave de
    # PUBLICAÇÃO dos pacotes (a privada fica fora do servidor, com o responsável pelo TI). Sem ela, nenhuma versão é aceita.
    agente_chave_servidor: str = ''
    agente_chave_publicacao: str = ''
    # Fase 06: ações remotas só por HTTPS (sessão do TI não trafega em claro). 0 só em teste/desenvolvimento.
    acoes_exigem_https: bool = True
    # Sessão / rede
    sessao_horas: int = 12
    colab_sessao_dias: int = 60  # colaborador: sessão longa no celular (portal, fase 02)
    portal_email_externo: bool = True  # portal aceita e-mail de fora de EMAIL_DOMINIOS (opção discreta no Entrar)
    fechar_resolvido_dias: int = 5  # "Resolvido" sem resposta do colaborador fecha sozinho em N dias (0 = nunca)
    cookie_seguro: bool = False  # True quando houver HTTPS interno (fase 04)
    proxy_confiavel: int = 0  # nº de proxies reversos na frente (ProxyFix); 0 = acesso direto
    proxy_ips: tuple = ('127.0.0.1', '::1')  # de onde o proxy conecta: só desses IPs os X-Forwarded-* valem
    # HTTPS interno (fase 04, docs/decisoes/0006-https-interno.md): endereço https; acesso por http é redirecionado para ele
    # (menos /e/<código> das etiquetas impressas em http, se https_exceto_etiquetas). HSTS só depois de validar.
    https_url: str = ''
    https_exceto_etiquetas: bool = True
    hsts_segundos: int = 0
    max_upload_mb: int = 200
    # Backups do próprio app (fase 04): cópia diária do banco + espelho dos uploads. Vazio = backup_folder.
    backups_folder: str = ''
    backup_dias: int = 14
    arquivos_env: tuple = field(default_factory=tuple)
    secret_key_gerada: bool = False

    @classmethod
    def do_ambiente(cls, base_dir=RAIZ, env=None, **sobrepor):
        """Lê .env/empresa.env (configuracao.py) e as variáveis do processo, valida e devolve a Config."""
        arquivos = ()
        if env is None:
            import configuracao  # arquivo comum a todos os projetos (raiz do sistema)
            arquivos = tuple(configuracao.carregar(base_dir))
            env = os.environ
        db_path = os.path.abspath(env.get('HELPDESK_DB') or os.path.join(base_dir, 'helpdesk.db'))
        uploads = os.path.abspath(env.get('HELPDESK_UPLOADS') or os.path.join(base_dir, 'uploads'))
        url = (env.get('URL_ETIQUETAS') or 'http://localhost:8000').strip().rstrip('/')
        if not url.startswith(('http://', 'https://')):
            raise ConfigErro(f'URL_ETIQUETAS={url!r} precisa começar com http:// ou https://.')
        dominios = env.get('EMAIL_DOMINIOS')
        ordem = tuple(dict.fromkeys(d.strip().lower().lstrip('@')
                                    for d in (dominios if dominios is not None else 'empresa.exemplo').split(',')
                                    if d.strip()))
        dominios = frozenset(ordem)
        chave, gerada = _chave_secreta((env.get('SECRET_KEY') or '').strip(), os.path.dirname(db_path))
        cfg = cls(
            db_path=db_path,
            upload_folder=uploads,
            backup_folder=os.path.join(os.path.dirname(db_path), 'backups'),
            secret_key=chave,
            secret_key_gerada=gerada,
            url_etiquetas=url,
            porta=_inteiro(env, 'PORTA', 8000, 1, 65535),
            admin_user=env.get('ADMIN_USER') or 'admin',
            admin_senha=env.get('ADMIN_SENHA') or None,
            email_modo=_modo(env, 'EMAIL_MODO', MODOS_EMAIL, 'smtp'),
            email_host=env.get('EMAIL_HOST') or 'smtp.gmail.com',
            email_porta=_inteiro(env, 'EMAIL_PORTA', 587, 1, 65535),
            email_usuario=env.get('EMAIL_USUARIO') or 'responsavel.ti@empresa.exemplo',
            email_senha=env.get('EMAIL_SENHA') or None,
            email_admin=env.get('EMAIL_ADMIN') or 'responsavel.ti@empresa.exemplo',
            email_dominios=dominios,
            email_dominios_ordem=ordem,
            url_painel=(env.get('URL_PAINEL') or 'http://suporte.empresa.exemplo').rstrip('/'),
            wpp_modo=_modo(env, 'WPP_MODO', MODOS_WPP, 'desligado'),
            agente_modo=_modo(env, 'AGENTE_MODO', MODOS_AGENTE, 'desligado'),
            wpp_gateway_url=(env.get('WPP_GATEWAY_URL') or 'http://127.0.0.1:8091').strip(),
            wpp_helpdesk_token=(env.get('WPP_HELPDESK_TOKEN') or '').strip(),
            wpp_template=(env.get('WPP_TEMPLATE') or 'helpdesk_atualizacao').strip(),
            email_entrada_modo=_modo(env, 'EMAIL_ENTRADA_MODO', MODOS_ENTRADA, 'desligado'),
            imap_host=(env.get('IMAP_HOST') or 'imap.gmail.com').strip(),
            imap_porta=_inteiro(env, 'IMAP_PORTA', 993, 1, 65535),
            imap_usuario=(env.get('IMAP_USUARIO') or '').strip(),
            imap_senha=env.get('IMAP_SENHA') or None,
            imap_pasta=(env.get('IMAP_PASTA') or 'INBOX').strip(),
            email_abre_chamado=_bool(env.get('EMAIL_ABRE_CHAMADO')),
            email_entrada_authserv=(env.get('EMAIL_ENTRADA_AUTHSERV') or 'mx.google.com').strip().lower(),
            resumo_hora=_hora(env, 'RESUMO_HORA', '07:30'),
            agente_chave_servidor=_chave_b64(env, 'AGENTE_CHAVE_SERVIDOR'),
            agente_chave_publicacao=_chave_b64(env, 'AGENTE_CHAVE_PUBLICACAO'),
            acoes_exigem_https=_bool(env.get('ACOES_EXIGEM_HTTPS'), True),
            sessao_horas=_inteiro(env, 'SESSAO_HORAS', 12, 1, 24 * 30),
            colab_sessao_dias=_inteiro(env, 'COLAB_SESSAO_DIAS', 60, 1, 365),
            portal_email_externo=_bool(env.get('PORTAL_EMAIL_EXTERNO'), True),
            fechar_resolvido_dias=_inteiro(env, 'FECHAR_RESOLVIDO_DIAS', 5, 0, 90),
            cookie_seguro=_bool(env.get('COOKIE_SEGURO')),
            proxy_confiavel=_inteiro(env, 'PROXY_CONFIAVEL', 0, 0, 5),
            proxy_ips=tuple(i.strip() for i in (env.get('PROXY_IPS') or '127.0.0.1,::1').split(',') if i.strip()),
            https_url=_https_url(env.get('HTTPS_URL')),
            https_exceto_etiquetas=_bool(env.get('HTTPS_EXCETO_ETIQUETAS'), True),
            hsts_segundos=_inteiro(env, 'HSTS_SEGUNDOS', 0, 0, 2 * 365 * 86400),
            max_upload_mb=_inteiro(env, 'MAX_UPLOAD_MB', 200, 1, 2048),
            backups_folder=os.path.abspath(env.get('HELPDESK_BACKUPS') or
                                           os.path.join(os.path.dirname(db_path), 'backups')),
            backup_dias=_inteiro(env, 'BACKUP_DIAS', 14, 1, 365),
            arquivos_env=arquivos,
        )
        return replace(cfg, **sobrepor) if sobrepor else cfg

    def avisos(self):
        """Problemas que não impedem de subir, mas merecem aviso no log."""
        saida = []
        if self.secret_key_gerada:
            saida.append('SECRET_KEY não definida: usando a chave aleatória de '
                         f'{os.path.join(os.path.dirname(self.db_path), ".secret_key")}.')
        if self.email_modo == 'smtp' and not self.email_senha:
            saida.append('EMAIL_MODO=smtp sem EMAIL_SENHA: os e-mails vão falhar (use EMAIL_MODO=log em teste).')
        if self.wpp_modo == 'enviar' and self.email_modo != 'smtp':
            saida.append('WPP_MODO=enviar com EMAIL_MODO diferente de smtp: tratado como instância de teste, o '
                         'WhatsApp só é registrado no log.')
        if self.wpp_modo == 'enviar' and len(self.wpp_helpdesk_token) < 32:
            saida.append('WPP_MODO=enviar sem WPP_HELPDESK_TOKEN (32+ caracteres): os WhatsApp vão falhar.')
        if self.email_entrada_modo != 'desligado' and not (self.imap_usuario and self.imap_senha):
            saida.append('EMAIL_ENTRADA_MODO ligado sem IMAP_USUARIO/IMAP_SENHA: a caixa não será lida.')
        if self.https_url and not self.cookie_seguro:
            saida.append('HTTPS_URL definido sem COOKIE_SEGURO=1: o cookie da sessão ainda pode trafegar em http.')
        if self.https_url and not self.proxy_confiavel:
            saida.append('HTTPS_URL definido sem PROXY_CONFIAVEL: o app não sabe que a conexão chegou em https e '
                         'redireciona sempre (ligue PROXY_CONFIAVEL=1 com o proxy reverso na frente).')
        return saida


def _hora(env, chave, padrao):
    valor = (env.get(chave) or padrao).strip()
    import re
    if not re.match(r'^([01]\d|2[0-3]):[0-5]\d$', valor):
        raise ConfigErro(f'{chave}={valor!r} inválido: use HH:MM (ex.: 07:30).')
    return valor


def _chave_b64(env, chave):
    """Chave Ed25519 em base64 (32 bytes). Vazia = não definida; malformada = o app não sobe."""
    import base64
    valor = (env.get(chave) or '').strip()
    if not valor:
        return ''
    try:
        ok = len(base64.b64decode(valor, validate=True)) == 32
    except ValueError:
        ok = False
    if not ok:
        raise ConfigErro(f'{chave} inválida: precisa ser base64 de 32 bytes (veja docs/agente.md).')
    return valor


def _https_url(valor):
    url = (valor or '').strip().rstrip('/')
    if url and (not url.startswith('https://') or '/' in url[len('https://'):]):
        raise ConfigErro(f'HTTPS_URL={url!r} precisa ser só o endereço, começando com https:// (ex.: '
                         'https://suporte.empresa.exemplo).')
    return url


def _chave_secreta(chave, pasta):
    """SECRET_KEY do .env; sem ela, uma chave aleatória guardada ao lado do banco (nunca um valor fixo no código)."""
    if chave:
        return chave, False
    arquivo = os.path.join(pasta, '.secret_key')
    try:
        with open(arquivo, encoding='utf-8') as f:
            chave = f.read().strip()
    except OSError:
        chave = ''
    if len(chave) < 32:
        chave = secrets.token_hex(32)
        try:
            os.makedirs(pasta, exist_ok=True)
            with open(arquivo, 'w', encoding='utf-8') as f:
                f.write(chave)
        except OSError:  # sem permissão: vale só até reiniciar (as sessões caem)
            log.warning('Não consegui gravar %s: a chave da sessão vale só até reiniciar.', arquivo)
    return chave, True
