"""E-mail de entrada (fase 07): respostas por e-mail viram mensagem no chamado e, opcionalmente, e-mail novo para a
caixa de suporte abre chamado. COMEÇA DESLIGADO (EMAIL_ENTRADA_MODO=desligado): ligar só depois de combinar com o
responsável pelo TI a caixa dedicada (docs/notificacoes.md).

Modos:
    desligado  não lê nada (padrão)
    log        lê a caixa SEM marcar como lida e só escreve no log o que faria (homologação)
    ler        processa e marca como lida

Validações (nada do que vem por e-mail é confiável):
- respostas automáticas (férias, "não entregue", listas) são ignoradas: Auto-Submitted, Precedence, X-Autoreply,
  relatório de entrega, remetente vazio, e o assunto típico de ausência;
- o servidor de e-mail precisa ter autenticado o remetente: o primeiro Authentication-Results tem de ser do provedor
  (authserv-id = EMAIL_ENTRADA_AUTHSERV, padrão mx.google.com) e trazer dmarc=pass com header.from = domínio do From,
  ou dkim=pass com header.d alinhado a ele. Sem isso, qualquer um forjaria o "From";
- resposta: o assunto tem de trazer o token `[#<chamado>-<assinatura>]` que a central põe nos e-mails ao colaborador
  (HMAC da SECRET_KEY com o chamado e o destinatário) E o remetente tem de ser o mesmo destinatário e o dono do
  chamado; o texto citado (a mensagem anterior) é cortado;
- abertura (EMAIL_ABRE_CHAMADO=1): só de domínio de EMAIL_DOMINIOS, com o mesmo limite por hora do portal;
- tamanho máximo, só a parte de texto (anexos do e-mail não entram nesta versão).
"""
import email
import email.policy
import hmac
import imaplib
import logging
import re
from email.utils import parseaddr

from ..datas import ha
from ..db.repositorios import portal as repo_portal
from .auditoria import Ator

log = logging.getLogger(__name__)

TAMANHO_MAX = 2 * 2**20
TEXTO_MAX = 5000
POR_RODADA = 20
RE_TOKEN = re.compile(r'\[#(\d{1,9})-([0-9a-f]{10})\]')
# Só os assuntos típicos de resposta automática (os cabeçalhos acima pegam a maioria); "Férias: ..." de verdade passa
RE_AUSENCIA = re.compile(r'^\s*(resposta autom[aá]tica|automatic reply|auto(matic)?[- ]?reply|out of (the )?office|'
                         r'aus[eê]ncia tempor[aá]ria|undeliverable|delivery status notification|'
                         r'n[aã]o entregue|mail delivery (failed|subsystem))', re.I)
_CITACAO = [re.compile(p, re.I | re.M) for p in (
    r'^\s*(Em|On)\s.{0,200}(escreveu|wrote)\s*:\s*$',
    r'^-{2,}\s*(Mensagem original|Original Message)\s*-{2,}',
    r'^_{5,}\s*$',
    r'^\s*(De|From):\s.+$\n^\s*(Enviad[oa]|Sent|Data|Date):',
)]


class Decisao:
    """O que fazer com um e-mail: acao em ('ignorar', 'responder', 'abrir'), motivo para o log."""

    def __init__(self, acao, motivo, **dados):
        self.acao, self.motivo, self.dados = acao, motivo, dados

    def __repr__(self):
        return f'Decisao({self.acao!r}, {self.motivo!r})'


def automatica(msg):
    if (msg.get('Auto-Submitted') or 'no').strip().lower() != 'no':
        return True
    if (msg.get('Precedence') or '').strip().lower() in ('bulk', 'junk', 'list', 'auto_reply'):
        return True
    if any(msg.get(h) for h in ('X-Autoreply', 'X-Autorespond', 'List-Id', 'List-Unsubscribe')):
        return True
    if msg.get_content_type() == 'multipart/report':
        return True
    if (msg.get('Return-Path') or '').strip() == '<>':
        return True
    return bool(RE_AUSENCIA.match(str(msg.get('Subject') or '')))


def _alinhado(dominio_assinatura, dominio_from):
    """DKIM alinhado (relaxado): o domínio que assinou é o do From ou o From é subdomínio dele."""
    d, f = dominio_assinatura.strip('.').lower(), dominio_from.strip('.').lower()
    return bool(d) and (f == d or f.endswith('.' + d))


def autenticado(msg, remetente, authserv_id):
    """O servidor que RECEBEU (o primeiro Authentication-Results, com o authserv-id esperado) confirmou que o From é
    do domínio dele: dmarc=pass com header.from igual ao domínio do From, ou dkim=pass com header.d alinhado.
    `dkim=pass` sozinho não basta: o atacante assina com o próprio domínio e põe o From da empresa."""
    resultados = msg.get_all('Authentication-Results') or []
    if not resultados or '@' not in remetente:
        return False
    partes = [p.strip() for p in str(resultados[0]).lower().split(';')]
    servidor = partes[0].split()[0] if partes and partes[0] else ''
    if not authserv_id or servidor != authserv_id.lower():  # cabeçalho posto pelo remetente, não pelo provedor
        return False
    dominio = remetente.rsplit('@', 1)[1].lower()
    for p in partes[1:]:
        campos = dict(c.split('=', 1) for c in re.findall(r'[\w.-]+=[^\s;()]+', p))
        if p.startswith('dmarc=pass') and campos.get('header.from', '').strip('.') == dominio:
            return True
        if p.startswith('dkim=pass') and _alinhado(campos.get('header.d', '') or campos.get('header.i', '')
                                                   .lstrip('@').rsplit('@', 1)[-1], dominio):
            return True
    return False


def texto_simples(msg):
    parte = msg.get_body(preferencelist=('plain',)) if msg.is_multipart() else msg
    if parte is None or parte.get_content_type() != 'text/plain':
        return ''
    try:
        return parte.get_content()
    except (LookupError, ValueError):
        return ''


def sem_citacao(texto):
    """Só o que a pessoa escreveu agora: corta na primeira marca de citação e tira linhas com '>'."""
    corte = len(texto)
    for r in _CITACAO:
        m = r.search(texto)
        if m:
            corte = min(corte, m.start())
    linhas = [ln for ln in texto[:corte].splitlines() if not ln.lstrip().startswith('>')]
    return '\n'.join(linhas).strip()[:TEXTO_MAX]


def decidir(conn, cfg, bruto):
    """Lê o e-mail e decide (sem gravar nada)."""
    from .central import assinatura
    if len(bruto) > TAMANHO_MAX:
        return Decisao('ignorar', 'grande demais')
    msg = email.message_from_bytes(bruto, policy=email.policy.default)
    remetente = parseaddr(str(msg.get('From') or ''))[1].strip().lower()
    nome = parseaddr(str(msg.get('From') or ''))[0].strip() or remetente.split('@')[0]
    if not remetente or '@' not in remetente:
        return Decisao('ignorar', 'sem remetente')
    if remetente == (cfg.imap_usuario or '').lower():  # o que o HelpDesk manda já sai com Auto-Submitted
        return Decisao('ignorar', 'enviado pela própria caixa')
    if automatica(msg):
        return Decisao('ignorar', 'resposta automática')
    if not autenticado(msg, remetente, cfg.email_entrada_authserv):
        return Decisao('ignorar', 'remetente não autenticado (sem dmarc/dkim pass do domínio do From)')
    assunto = str(msg.get('Subject') or '')
    texto = sem_citacao(texto_simples(msg))
    m = RE_TOKEN.search(assunto)
    if m:
        chamado_id, token = int(m.group(1)), m.group(2)
        if not hmac.compare_digest(token, assinatura(cfg.secret_key.encode(), chamado_id, remetente)):
            return Decisao('ignorar', 'token do assunto não confere com o remetente')
        if not texto:
            return Decisao('ignorar', 'resposta sem texto')
        return Decisao('responder', 'resposta ao chamado', chamado=chamado_id, email=remetente, nome=nome,
                       texto=texto)
    if not cfg.email_abre_chamado:
        return Decisao('ignorar', 'sem token e abertura por e-mail desligada')
    dominio = remetente.rsplit('@', 1)[-1]
    if cfg.email_dominios and dominio not in cfg.email_dominios:
        return Decisao('ignorar', 'domínio fora de EMAIL_DOMINIOS')
    from .portal import CHAMADOS_HORA_CONTA
    if repo_portal.abertos_hoje_por(conn, remetente, ha(minutos=60)) >= CHAMADOS_HORA_CONTA:
        return Decisao('ignorar', 'limite de chamados por hora')
    corpo = '\n\n'.join(x for x in (re.sub(r'^\s*(RE|ENC|FW|FWD)\s*:\s*', '', assunto, flags=re.I).strip(), texto)
                        if x)[:TEXTO_MAX]
    if not corpo:
        return Decisao('ignorar', 'e-mail vazio')
    return Decisao('abrir', 'chamado novo por e-mail', email=remetente, nome=nome[:120], texto=corpo)


def aplicar(conn, correio, d):
    """Grava a decisão. -> mensagens para enviar depois do commit."""
    from . import chamados as svc
    from . import portal
    if d.acao == 'responder':
        c = portal.obter(conn, d.dados['chamado'], d.dados['email'])
        if not c or c.get('papel') != 'dono':
            log.info('E-mail de entrada ignorado: chamado #%s não é de %s', d.dados['chamado'], d.dados['email'])
            return []
        colab = {'nome': d.dados['nome'], 'email': d.dados['email']}
        ator = Ator(d.dados['email'], 'colaborador', 'e-mail', d.dados['nome'])
        try:
            return portal.enviar_mensagem(conn, ator, correio, c, colab, d.dados['texto'])
        except portal.Erro as erro:
            log.info('Resposta por e-mail recusada no chamado #%s: %s', c['id'], erro)
            return []
    if d.acao == 'abrir':
        _id, msgs = svc.abrir_pelo_formulario(conn, correio, d.dados['nome'], d.dados['email'], d.dados['texto'],
                                              origem='email')
        return msgs
    return []


def processar_bruto(e, bruto):
    """Decide e (no modo 'ler') grava um e-mail. -> Decisao."""
    with e.banco.conexao() as conn:
        d = decidir(conn, e.config, bruto)
        if e.config.email_entrada_modo != 'ler' or d.acao == 'ignorar':
            log.info('[EMAIL_ENTRADA_MODO=%s] %s: %s', e.config.email_entrada_modo, d.acao, d.motivo)
            return d
        msgs = aplicar(conn, e.correio, d)
    log.info('E-mail de entrada: %s (%s)', d.acao, d.motivo)
    e.correio.enviar(msgs)
    return d


def ler_caixa(e):
    """Uma rodada na caixa (IMAP com SSL): até POR_RODADA não lidas. No modo 'log' nada é marcado como lido."""
    cfg = e.config
    if not (cfg.imap_usuario and cfg.imap_senha):
        return
    try:
        with imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_porta, timeout=30) as imap:
            imap.login(cfg.imap_usuario, cfg.imap_senha)
            imap.select(cfg.imap_pasta, readonly=cfg.email_entrada_modo != 'ler')
            _, dados = imap.search(None, 'UNSEEN')
            for num in (dados[0].split() if dados and dados[0] else [])[:POR_RODADA]:
                _, partes = imap.fetch(num, '(BODY.PEEK[])')
                bruto = next((p[1] for p in partes if isinstance(p, tuple)), b'')
                try:
                    processar_bruto(e, bruto)
                except Exception:  # fica como não lida: tenta de novo na próxima rodada
                    log.exception('E-mail de entrada: falha ao processar uma mensagem')
                    continue
                if cfg.email_entrada_modo == 'ler':
                    imap.store(num, '+FLAGS', '\\Seen')
    except (OSError, imaplib.IMAP4.error) as erro:
        log.error('Caixa de entrada (IMAP %s): %s', cfg.imap_host, erro)
