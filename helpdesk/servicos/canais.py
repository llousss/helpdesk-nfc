"""Adaptadores dos canais da central de notificações (fase 07): como cada mensagem da fila vira e-mail ou WhatsApp.

- E-mail: junta as partes do grupo num texto só, gera a versão HTML (responsiva, acessível) e envia pelo `Correio`
  (SMTP) ou só registra (EMAIL_MODO=log). Com a leitura da caixa ligada (EMAIL_ENTRADA_MODO), o assunto leva o token
  que identifica a resposta (servicos/entrada_email.py).
- WhatsApp: texto curto pelo `wpp-gateway` da empresa (token próprio do HelpDesk). Fora da janela de 24 h da Meta, o
  gateway usa o template aprovado (WPP_TEMPLATE) com os mesmos dados. WPP_MODO=log só registra; e o HelpDesk se
  recusa a enviar WhatsApp se o e-mail não estiver em `smtp` (instância de teste nunca dispara nada).

Cada adaptador devolve 'enviado' ou 'registrado' (modo log) ou levanta `ErroCanal` (temporario=True: a central tenta de
novo mais tarde; False: desiste na hora, ex.: telefone inválido).
"""
import html as html_mod
import http.client
import json
import logging
import re

from ..datas import ler_data

log = logging.getLogger(__name__)


class ErroCanal(Exception):
    def __init__(self, msg, temporario=True):
        super().__init__(msg)
        self.temporario = temporario


# ---------------------------------------------------------------- texto agrupado

_ASSINATURA = ('Atenciosamente,', 'Equipe de TI')


def _miolo(corpo):
    """Corpo sem a saudação ("Olá, Fulano!") e sem a assinatura: para juntar várias partes num e-mail só."""
    linhas = corpo.strip('\n').splitlines()
    while linhas and not linhas[0].strip():
        linhas.pop(0)
    if linhas and linhas[0].startswith('Olá'):
        linhas.pop(0)
    while linhas and (not linhas[-1].strip() or linhas[-1].strip() in _ASSINATURA):
        linhas.pop()
    return '\n'.join(linhas).strip('\n')


def _hora_local(quando):
    dt = ler_data(quando)
    return dt.astimezone().strftime('%H:%M') if dt else ''


def juntar_partes(partes, chamado_id):
    """-> (assunto, corpo). Uma parte: igual à original. Várias: um e-mail com cada novidade em ordem."""
    if len(partes) == 1:
        return partes[0]['assunto'], partes[0]['corpo']
    saudacao = next((ln for ln in partes[-1]['corpo'].strip().splitlines() if ln.startswith('Olá')), '')
    blocos = []
    for p in partes:
        hora = _hora_local(p.get('quando'))
        blocos.append(f"■ {p['assunto']}{f' ({hora})' if hora else ''}\n\n{_miolo(p['corpo'])}")
    # assunto da novidade mais recente (já traz o nº do chamado) + quantas vieram junto
    extra = len(partes) - 1
    assunto = f"{partes[-1]['assunto']} (+{extra} novidade{'s' if extra > 1 else ''})"
    if f'#{chamado_id}' not in assunto:
        assunto = f'Chamado #{chamado_id}: {assunto}'
    corpo = (f"\n{saudacao + chr(10) * 2 if saudacao else ''}Houve {len(partes)} novidades no chamado #{chamado_id}, "
             'juntadas aqui num e-mail só:\n\n' + '\n\n'.join(blocos) + '\n\nEquipe de TI\n')
    return assunto, corpo


# ---------------------------------------------------------------- HTML do e-mail

_URL = re.compile(r'(https?://[^\s<>"]+)')


def _linkar(texto_escapado):
    return _URL.sub(lambda m: f'<a href="{m.group(1)}" style="color:#0a58ca;text-decoration:underline">'
                              f'{m.group(1)}</a>', texto_escapado)


def para_html(assunto, corpo, link_principal=None):
    """Versão HTML do e-mail de texto: uma coluna de até 600 px (celular e desktop), fonte do sistema, contraste AA,
    `lang`, sem imagem nem script externo (nada a bloquear, nada que rastreie). O texto é o mesmo da versão texto."""
    paragrafos = []
    for bloco in re.split(r'\n\s*\n', corpo.strip()):
        linhas = [_linkar(html_mod.escape(ln)) for ln in bloco.splitlines()]
        if linhas and linhas[0].startswith('■ '):
            titulo = linhas.pop(0)[2:]
            paragrafos.append(f'<h2 style="margin:24px 0 8px;font-size:17px;line-height:1.35;color:#212529">'
                              f'{titulo}</h2>')
            if not linhas:
                continue
        paragrafos.append('<p style="margin:0 0 14px;font-size:16px;line-height:1.5;color:#212529">'
                          + '<br>'.join(linhas) + '</p>')
    botao = ''
    if link_principal:
        botao = (f'<p style="margin:20px 0 8px"><a href="{html_mod.escape(link_principal)}" '
                 'style="display:inline-block;background:#0a58ca;color:#ffffff;text-decoration:none;font-weight:600;'
                 'font-size:16px;padding:12px 22px;border-radius:6px">Abrir o chamado</a></p>')
    previa = html_mod.escape(re.sub(r'\s+', ' ', corpo).strip()[:120])
    return f'''<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{html_mod.escape(assunto)}</title></head>
<body style="margin:0;padding:0;background:#f1f3f5">
<div style="display:none;max-height:0;overflow:hidden">{previa}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f1f3f5"><tr><td align="center"
 style="padding:16px 8px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;
 border-radius:8px;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif">
<tr><td style="background:#212529;color:#ffffff;padding:14px 20px;border-radius:8px 8px 0 0;font-size:15px;
 font-weight:600">Suporte TI</td></tr>
<tr><td style="padding:20px">
<h1 style="margin:0 0 16px;font-size:20px;line-height:1.3;color:#212529">{html_mod.escape(assunto)}</h1>
{''.join(paragrafos)}{botao}
</td></tr>
<tr><td style="padding:12px 20px 18px;border-top:1px solid #dee2e6;font-size:13px;line-height:1.5;color:#495057">
Mensagem automática do HelpDesk do TI. Para mudar o que você recebe, abra Preferências no Suporte TI.</td></tr>
</table></td></tr></table></body></html>'''


EVENTOS_DA_TI = {'novo', 'mensagem', 'mais_um', 'sla'}


def link_do_chamado(correio, n, partes):
    """Link do botão do HTML, montado pelo sistema (nunca tirado do corpo, que tem texto do usuário): painel do TI para
    os avisos do TI, portal para o colaborador."""
    if not n['chamado_id']:
        return None
    if n['destino'] == (correio.admin or '').lower() or any(p.get('evento') in EVENTOS_DA_TI for p in partes):
        return f"{correio.url_painel}/admin/chamado/{int(n['chamado_id'])}"
    return f"{correio.url_portal}/chamado/{int(n['chamado_id'])}"


# ---------------------------------------------------------------- e-mail

class Email:
    def __init__(self, correio, token_assunto=None):
        self.correio = correio
        self.token_assunto = token_assunto  # função (chamado_id, destino) -> texto, ou None

    def enviar(self, n, partes):
        assunto, corpo = juntar_partes(partes, n['chamado_id'])
        if self.token_assunto and n['chamado_id'] and n['destino'] != (self.correio.admin or '').lower():
            assunto = f"{assunto} {self.token_assunto(n['chamado_id'], n['destino'])}"
        html = para_html(assunto, corpo, link_do_chamado(self.correio, n, partes))
        cabecalhos = {'Auto-Submitted': 'auto-generated', 'X-Auto-Response-Suppress': 'All'}
        if self.correio.modo != 'smtp':
            self.correio.registrar_log(n['destino'], assunto, corpo, n['marca'], html)
            return 'registrado'
        try:
            self.correio.enviar_um(n['destino'], assunto, corpo, html, cabecalhos)
        except Exception as e:
            import smtplib
            permanente = isinstance(e, smtplib.SMTPRecipientsRefused)
            raise ErroCanal(f'{type(e).__name__}: {str(e)[:200]}', temporario=not permanente) from None
        return 'enviado'


# ---------------------------------------------------------------- WhatsApp (wpp-gateway)

TOKEN_MIN = 32
_RE_URL_GATEWAY = re.compile(r'^http://(127\.0\.0\.1|localhost):(\d{2,5})/?$')
ROTA_GATEWAY = '/interno/helpdesk/mensagens'


def telefone_valido(tel):
    """Só dígitos, com DDI 55: '11 91234-5678' -> '5511912345678'. None se não parece celular do Brasil."""
    d = re.sub(r'\D', '', tel or '')
    if len(d) in (10, 11):
        d = '55' + d
    return d if len(d) in (12, 13) and d.startswith('55') else None


def texto_wpp(n, partes, url_portal):
    """Texto curto (cabe na notificação do celular) + link do chamado."""
    ultimo = partes[-1]
    resumo = ultimo.get('resumo') or ultimo['assunto']
    extra = f' (+{len(partes) - 1} novidade{"s" if len(partes) > 2 else ""})' if len(partes) > 1 else ''
    link = f"{url_portal}/chamado/{n['chamado_id']}" if n['chamado_id'] else url_portal
    return f"Suporte TI · chamado #{n['chamado_id']}\n{resumo}{extra}\nVer: {link}"


class WhatsApp:
    """Cliente do wpp-gateway (só 127.0.0.1, token X-Painel-Token = WPP_HELPDESK_TOKEN). Contrato em
    docs/notificacoes.md: POST /interno/helpdesk/mensagens {telefone, texto, template: {nome, parametros}}."""

    def __init__(self, cfg, email_modo):
        self.modo = cfg.wpp_modo
        self.url = cfg.wpp_gateway_url
        self.token = cfg.wpp_helpdesk_token
        self.template = cfg.wpp_template
        self.url_portal = cfg.url_etiquetas
        self.email_modo = email_modo
        self.registrados = []  # testes: (telefone, texto)

    @property
    def efetivo(self):
        """'enviar' só vale com o e-mail também em smtp: instância de teste (EMAIL_MODO=log) nunca dispara WhatsApp,
        mesmo que alguém copie o .env de produção errado."""
        if self.modo == 'enviar' and self.email_modo != 'smtp':
            return 'log'
        return self.modo

    def enviar(self, n, partes):
        texto = texto_wpp(n, partes, self.url_portal)
        if self.efetivo != 'enviar':
            log.info('[WPP_MODO=%s] não enviado: para=...%s chamado=%s', self.efetivo, n['destino'][-4:],
                     n['chamado_id'])
            self.registrados.append((n['destino'], texto))
            return 'registrado'
        ultimo = partes[-1]
        corpo = {'telefone': n['destino'], 'texto': texto, 'referencia': f"helpdesk:{n['id']}",
                 'template': {'nome': self.template,
                              'parametros': [(ultimo.get('nome') or 'colaborador').split()[0][:30],
                                             f"#{n['chamado_id']}", (ultimo.get('resumo') or ultimo['assunto'])[:60]]}}
        self._post(corpo)
        return 'enviado'

    def _post(self, corpo):
        if len(self.token or '') < TOKEN_MIN:
            raise ErroCanal('Falta WPP_HELPDESK_TOKEN (32+ caracteres), o mesmo valor do .env do wpp-gateway.')
        m = _RE_URL_GATEWAY.match(self.url or '')
        if not m:  # o gateway só aceita a própria máquina; outro endereço mandaria o token para fora
            raise ErroCanal('WPP_GATEWAY_URL inválido: use http://127.0.0.1:<porta>.', temporario=False)
        conn = http.client.HTTPConnection('127.0.0.1', int(m.group(2)), timeout=20)
        try:
            conn.request('POST', ROTA_GATEWAY, body=json.dumps(corpo).encode(),
                         headers={'X-Painel-Token': self.token, 'Content-Type': 'application/json'})
            resp = conn.getresponse()
            bruto = resp.read(65536)
            status = resp.status
        except (OSError, http.client.HTTPException) as e:
            raise ErroCanal(f'wpp-gateway não respondeu ({type(e).__name__})') from None
        finally:
            conn.close()
        if status < 400:
            return
        try:
            msg = (json.loads(bruto or b'{}') or {}).get('erro')
        except (ValueError, AttributeError):
            msg = None
        # 400/404/409/422: pedido recusado (telefone inválido, template não aprovado, rota inexistente): não adianta
        # repetir. 401/403/5xx: configuração ou serviço fora: tenta de novo mais tarde.
        raise ErroCanal(f'wpp-gateway HTTP {status}: {msg or "sem detalhe"}',
                        temporario=status not in (400, 404, 409, 422))

