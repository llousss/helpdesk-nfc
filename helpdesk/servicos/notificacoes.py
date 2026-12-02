"""Textos das notificações do HelpDesk e o envio de e-mail (SMTP).

Desde a fase 07 nada sai direto daqui: `Correio.enviar(msgs)` põe as mensagens na central de notificações
(servicos/central.py), que decide os canais (e-mail, WhatsApp, sino) pelas preferências de cada pessoa, agrupa,
deduplica e envia em segundo plano com retentativa. Cada função abaixo devolve uma `Mensagem` (tupla
(destinatário, assunto, corpo[, marca]) com o evento e o chamado), e quem chama envia DEPOIS do commit.

EMAIL_MODO (no .env / empresa.env; lido em helpdesk/config.py):
    smtp       envia de verdade (padrão, igual ao comportamento antigo)
    log        só escreve no log o destinatário e o assunto (homologação e testes)
    desligado  não faz nada

Quem recebe o quê (regra do "+1" sem spam):
    chamado novo         -> confirmação para quem abriu + aviso para o TI (como antes)
    +1                   -> nada para quem deu o +1 (a tela já confirma); o TI recebe UM aviso
                            quando o chamado chega a PESSOAS_ALERTA pessoas, e mais nenhum
    Em Andamento         -> só quem abriu (como antes)
    Concluído            -> quem abriu (como antes) e cada pessoa do +1 que deixou e-mail
    Precisamos de você   -> quem abriu (fase 02)
    Resposta do TI       -> quem abriu (fase 02); nota interna nunca gera e-mail
    Mensagem/reabertura  -> o TI (EMAIL_ADMIN), quando o colaborador escreve ou diz que não resolveu
    Atualização de aviso -> quem abriu e o +1 de cada chamado ligado ao aviso (uma mensagem por pessoa)
    Código de acesso     -> a pessoa (sempre, mesmo com os avisos desligados)

Preferências: servicos/preferencias.py (fase 07). Em EMAIL_MODO=log, só o e-mail do código de acesso vai com o corpo
para o log (é o único jeito de entrar em teste).
"""
import logging
import smtplib
import string
import threading
from contextlib import contextmanager
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr

log = logging.getLogger(__name__)

PESSOAS_ALERTA = 3


class Mensagem(tuple):
    """(destinatário, assunto, corpo[, marca]) + o que a central precisa: evento (servicos/preferencias.py), chamado,
    urgente (ignora silêncio e agrupamento), resumo (uma linha: sino e WhatsApp) e nome (saudação no WhatsApp).
    Continua sendo uma tupla: o código e os testes antigos leem m[0], m[1], m[2]."""

    def __new__(cls, dest, assunto, corpo, marca=None, *, evento='', chamado=None, urgente=False, resumo='',
                nome=''):
        obj = super().__new__(cls, (dest, assunto, corpo) + ((marca,) if marca else ()))
        obj.evento, obj.chamado, obj.urgente, obj.resumo, obj.nome = evento, chamado, urgente, resumo, nome
        return obj

    def com_marca(self, marca):
        return Mensagem(*self[:3], marca, evento=self.evento, chamado=self.chamado, urgente=self.urgente,
                        resumo=self.resumo, nome=self.nome)


def metadados(m):
    """Evento/chamado/urgente de uma mensagem (tupla simples, de código antigo, vira e-mail avulso)."""
    return (getattr(m, 'evento', ''), getattr(m, 'chamado', None), getattr(m, 'urgente', False),
            getattr(m, 'resumo', ''), getattr(m, 'nome', ''))

# ---------------------------------------------------------------- textos editáveis (Configurações, fase 04)
# Assunto e parágrafo de abertura dos e-mails ao colaborador. O resto do corpo (equipamento, descrição, link) é fixo.
# Marcadores: {id} {nome} {primeiro_nome} {titulo}. Formatação própria (sem str.format: nada de {id.__class__}).
MARCADORES = {'id': 'número do chamado', 'nome': 'nome de quem abriu', 'primeiro_nome': 'primeiro nome',
              'titulo': 'resumo do problema'}
TEXTOS_PADRAO = {
    'confirmacao': {'rotulo': 'Chamado recebido', 'assunto': 'Confirmacao de Chamado #{id}',
                    'abertura': 'Recebemos seu chamado de suporte (ID: #{id}).\n'
                                'Nossa equipe de TI já foi notificada e em breve iniciará o atendimento.'},
    'em_analise': {'rotulo': 'Em atendimento', 'assunto': 'Chamado #{id} em Analise',
                   'abertura': 'Seu chamado de suporte (ID: #{id}) entrou em análise.\n'
                               'Um técnico da equipe de TI já está trabalhando na solução do seu problema neste '
                               'momento.\n\nVocê será notificado assim que o chamado for concluído.'},
    'conclusao': {'rotulo': 'Chamado concluído', 'assunto': 'Chamado #{id} Concluído',
                  'abertura': 'Seu chamado de suporte (ID: #{id}) foi concluído pela nossa equipe de TI.'},
    'resposta_ti': {'rotulo': 'Resposta do TI', 'assunto': 'Chamado #{id}: nova resposta do TI', 'abertura': ''},
    'precisamos_de_voce': {'rotulo': 'O TI precisa de você',
                           'assunto': 'Chamado #{id}: o TI precisa de uma resposta sua',
                           'abertura': 'O TI precisa de uma informação sua para continuar o chamado #{id} ({titulo}).'},
}
_textos = {}  # o que o administrador salvou (Configurações > Textos dos e-mails); vazio = padrões


def definir_textos(salvos):
    """Troca os textos em uso (chamado ao carregar as configurações). Só entram modelos válidos."""
    global _textos
    novos = {}
    for tipo, campos in (salvos.items() if isinstance(salvos, dict) else ()):
        if tipo in TEXTOS_PADRAO and isinstance(campos, dict):
            novos[tipo] = {c: v for c, v in campos.items()
                           if c in ('assunto', 'abertura') and isinstance(v, str) and problema_modelo(v) is None}
    _textos = novos


def problema_modelo(texto):
    """None se o modelo é válido; senão o texto do problema (marcador desconhecido, chave sem par...)."""
    try:
        partes = list(string.Formatter().parse(texto))
    except ValueError:
        return 'Há uma chave { ou } sem par. Use os marcadores assim: {id}.'
    for _, campo, formato, conversao in partes:
        if campo is None:
            continue
        if campo not in MARCADORES or formato or conversao:
            return f'Marcador desconhecido: {{{campo}}}. Use só ' + ', '.join(f'{{{m}}}' for m in MARCADORES) + '.'
    return None


def formatar_modelo(modelo, valores):
    saida = []
    for literal, campo, _, _ in string.Formatter().parse(modelo):
        saida.append(literal)
        if campo is not None:
            saida.append(str(valores.get(campo, '')))
    return ''.join(saida)


def texto_configurado(tipo, campo, c):
    """Assunto/abertura do e-mail `tipo` para o chamado `c` (o salvo, se válido; senão o padrão)."""
    modelo = _textos.get(tipo, {}).get(campo, TEXTOS_PADRAO[tipo][campo])
    nome = c.get('nome') or ''
    valores = {'id': c.get('id', ''), 'nome': nome, 'primeiro_nome': (nome.split() or [''])[0],
               'titulo': _titulo(c)}
    try:
        resultado = formatar_modelo(modelo, valores)
    except ValueError:
        resultado = formatar_modelo(TEXTOS_PADRAO[tipo][campo], valores)
    if campo == 'assunto':  # cabeçalho: uma linha só
        resultado = ' '.join(resultado.split())[:200]
    return resultado


def textos_atuais():
    return {tipo: {'rotulo': p['rotulo'], 'assunto': _textos.get(tipo, {}).get('assunto', p['assunto']),
                   'abertura': _textos.get(tipo, {}).get('abertura', p['abertura'])}
            for tipo, p in TEXTOS_PADRAO.items()}


class Correio:
    """E-mail conforme EMAIL_MODO. `cfg` é a helpdesk.config.Config (nada é lido do ambiente aqui).

    `enviar(msgs)` é a porta de entrada de TODAS as notificações: com `banco` (o app), põe na central (fila
    persistente); sem banco (scripts antigos), envia direto como antes. O envio de verdade (`enviar_um`) é chamado pela
    central, um e-mail por vez, reaproveitando a conexão SMTP dentro de uma rodada (`sessao`)."""

    def __init__(self, cfg, banco=None):
        self.cfg = cfg
        self.banco = banco
        self.modo = cfg.email_modo
        self.host = cfg.email_host
        self.porta = cfg.email_porta
        self.usuario = cfg.email_usuario
        self.senha = cfg.email_senha
        self.admin = cfg.email_admin
        self.url_painel = cfg.url_painel
        self.url_portal = cfg.url_etiquetas  # mesmo endereço da etiqueta (abre no celular, na rede da empresa)
        # Os formulários são públicos na rede: e-mail só sai para estes domínios (e para o TI), para o HelpDesk
        # não virar um disparador de texto livre para qualquer endereço. Vazio = sem restrição.
        self.dominios = set(cfg.email_dominios)
        self._enviados = []  # usado pelos testes (modo log): (destinatário, assunto)
        self._corpos = []  # idem, com o corpo: (destinatário, assunto, corpo)
        self.html = []  # idem, a versão HTML: (destinatário, html)
        self.acordar = threading.Event()  # a central acorda a tarefa de envio quando chega mensagem nova
        self.processar_ao_ler = None  # testes: processa a fila antes de ler `enviados`/`corpos`
        self._smtp = None

    @property
    def enviados(self):
        if self.processar_ao_ler:
            self.processar_ao_ler()
        return self._enviados

    @property
    def corpos(self):
        if self.processar_ao_ler:
            self.processar_ao_ler()
        return self._corpos

    def permitido(self, endereco):
        endereco = (endereco or '').strip().lower()
        if not endereco:
            return False
        return not self.dominios or endereco == self.admin.lower() or endereco.rsplit('@', 1)[-1] in self.dominios

    def aceita(self, m):
        """O e-mail pode sair para este destinatário? marca 'codigo' (código de acesso) ou 'conta' (dono de conta do
        portal, posta por `filtrar`): vale mesmo fora de EMAIL_DOMINIOS, porque o endereço foi digitado pela própria
        pessoa ou já provou ser dela."""
        if self.permitido(m[0]) or (len(m) > 3 and m[3]):
            return True
        log.info('E-mail não enviado (domínio fora de EMAIL_DOMINIOS): para=%s assunto=%s', m[0], m[1])
        return False

    def enviar(self, mensagens):
        """mensagens: lista de Mensagem/tuplas (destinatário, assunto, corpo[, marca]). Chamar depois do commit."""
        mensagens = [m for m in mensagens if m and m[0]]
        if not mensagens:
            return
        if self.banco is None:
            self._enviar_direto([m for m in mensagens if self.aceita(m)])
            return
        from . import central
        try:
            with self.banco.conexao() as conn:
                central.enfileirar(conn, self, mensagens)
        except Exception:  # a fila nunca derruba a tela que já gravou o chamado
            log.exception('Central de notificações: falha ao pôr %d mensagem(ns) na fila', len(mensagens))
            return
        self.acordar.set()

    def _enviar_direto(self, mensagens):
        if not mensagens or self.modo == 'desligado':
            return
        if self.modo != 'smtp':
            for m in mensagens:
                self.registrar_log(m[0], m[1], m[2], m[3] if len(m) > 3 else None)
            return
        threading.Thread(target=self._enviar_lote_smtp, args=(mensagens,), daemon=True).start()

    def _enviar_lote_smtp(self, mensagens):
        try:
            with self.sessao():
                for m in mensagens:
                    try:
                        self.enviar_um(m[0], m[1], m[2])
                    except Exception as e:  # um destinatário ruim não derruba os outros
                        log.error('Falha ao enviar para %s: %s', m[0], e)
        except Exception as e:
            log.error('ERRO AO ENVIAR E-MAIL (%d mensagens): %s', len(mensagens), e)

    # ------------------------------------------------ envio de uma mensagem (usado pela central)

    def registrar_log(self, dest, assunto, corpo, marca=None, html=None):
        log.info('[EMAIL_MODO=%s] não enviado: para=%s assunto=%s', self.modo, dest, assunto)
        if marca == 'codigo':  # código de acesso: em teste, o código só existe aqui
            log.info('[EMAIL_MODO=%s] corpo para %s:%s', self.modo, dest, corpo.rstrip())
        self._enviados.append((dest, assunto))
        self._corpos.append((dest, assunto, corpo))
        if html:
            self.html.append((dest, html))

    @contextmanager
    def sessao(self):
        """Uma conexão SMTP para várias mensagens (aberta só se alguma for mesmo enviada)."""
        try:
            yield self
        finally:
            if self._smtp is not None:
                try:
                    self._smtp.quit()
                except Exception:  # noqa: S110 (fechar a conexão é cortesia; a rodada já terminou)
                    pass
                self._smtp = None

    def _conexao(self):
        if self._smtp is None:
            smtp = smtplib.SMTP(self.host, self.porta, timeout=30)
            smtp.starttls()
            smtp.login(self.usuario, self.senha)
            self._smtp = smtp
        return self._smtp

    def enviar_um(self, dest, assunto, corpo, html=None, cabecalhos=None):
        """Envia já (SMTP). Erro de envio sobe para quem chamou decidir (a central reagenda)."""
        msg = EmailMessage()
        msg.set_content(corpo)
        if html:
            msg.add_alternative(html, subtype='html')
        msg['Subject'] = assunto
        msg['From'] = formataddr(('HelpDesk TI', self.usuario))
        msg['To'] = dest
        for chave, valor in (cabecalhos or {}).items():
            msg[chave] = valor
        try:
            self._conexao().send_message(msg)
        except (smtplib.SMTPServerDisconnected, OSError):
            self._smtp = None  # conexão caiu no meio da rodada: a próxima mensagem abre outra
            raise
        log.info('E-mail enviado: para=%s assunto=%s', dest, assunto)


def _linha_equip(eq):
    if not eq:
        return ''
    local = ' · '.join(x for x in (eq['setor'], eq['local']) if x)
    return f"Equipamento: {eq['nome']} ({eq['codigo']}){' — ' + local if local else ''}\n"


def _sufixo_equip(eq):
    return f" - {eq['codigo']} {eq['nome']}" if eq else ''


def _acompanhe(link, texto='Acompanhe e converse com o TI'):
    return f'{texto}: {link}' + chr(10) * 2 if link else ''


def confirmacao(c, eq, link=None):
    return Mensagem(c['email'], texto_configurado('confirmacao', 'assunto', c), f"""
Olá, {c['nome']}!

{texto_configurado('confirmacao', 'abertura', c)}

{_linha_equip(eq)}Descrição do problema reportado:
"{c['descricao']}"

{_acompanhe(link)}Atenciosamente,
Equipe de TI
""", evento='recebido', chamado=c['id'], resumo='Recebemos seu chamado.', nome=c['nome'])


def aviso_admin_novo(correio, c, eq):
    return Mensagem(correio.admin, f"🔔 Novo Chamado #{c['id']} - {c['nome']}{_sufixo_equip(eq)}", f"""
NOVO CHAMADO ABERTO! 🔔

ID: #{c['id']}
Solicitante: {c['nome']} ({c['email']})
Horário: {datetime.now():%d/%m/%Y %H:%M}
{_linha_equip(eq)}{'Aberto pela etiqueta do equipamento (QR/NFC).' + chr(10) if c.get('origem') == 'etiqueta' else ''}
Descrição do Problema:
"{c['descricao']}"

Acesse o painel para responder:
{correio.url_painel}/admin
""", evento='novo', chamado=c['id'], resumo=f"{c['nome']}: {_titulo(c)}")


def aviso_admin_prioridade(correio, c, eq, pessoas):
    nomes = ', '.join([c['nome']] + [p['nome'] for p in c['mais_um']])
    return Mensagem(correio.admin, f"⚠️ Chamado #{c['id']} já tem {pessoas} pessoas afetadas{_sufixo_equip(eq)}", f"""
O chamado #{c['id']} chegou a {pessoas} pessoas com o mesmo problema.

{_linha_equip(eq)}Problema: {c['problema'] or c['descricao']}
Situação: {c['status']}
Pessoas: {nomes}

Este aviso é enviado uma vez só por chamado. Os próximos "+1" aparecem só no painel:
{correio.url_painel}/admin
""", evento='mais_um', chamado=c['id'], resumo=f'{pessoas} pessoas com o mesmo problema')


def em_analise(c, eq, link=None):
    return Mensagem(c['email'], texto_configurado('em_analise', 'assunto', c), f"""
Olá, {c['nome']}!

{texto_configurado('em_analise', 'abertura', c)}

{_linha_equip(eq)}Descrição do problema reportado:
"{c['descricao']}"

{_acompanhe(link)}Atenciosamente,
Equipe de TI
""", evento='andamento', chamado=c['id'], resumo='Um técnico começou a atender.', nome=c['nome'])


def _bloco_solucao(solucao):
    return f'O que foi feito:\n"{solucao}"\n\n' if solucao else ''


_PROXIMO_CONCLUSAO = 'Confirme se resolveu (ou diga que ainda não resolveu) pelo link abaixo.'
_PROXIMO_CONCLUSAO_V1 = 'Caso o problema persista ou tenha alguma dúvida, por favor, abra um novo chamado.'


def conclusao(c, eq, solucao, link=None):
    return Mensagem(c['email'], texto_configurado('conclusao', 'assunto', c), f"""
Olá, {c['nome']}!

{texto_configurado('conclusao', 'abertura', c)}

{_PROXIMO_CONCLUSAO if link else _PROXIMO_CONCLUSAO_V1}

{_linha_equip(eq)}{_bloco_solucao(solucao)}Descrição do problema reportado:
"{c['descricao']}"

{_acompanhe(link, 'Confirmar ou reabrir')}Atenciosamente,
Equipe de TI
""", evento='concluido', chamado=c['id'], resumo='O TI concluiu: confirme se resolveu.', nome=c['nome'])


def conclusao_mais_um(c, eq, solucao, pessoa):
    return Mensagem(pessoa['email'], f"Chamado #{c['id']} Concluído", f"""
Olá, {pessoa['nome']}!

O problema que você também relatou (chamado #{c['id']}) foi resolvido pela equipe de TI.

{_linha_equip(eq)}Problema: {c['problema'] or c['descricao']}
{_bloco_solucao(solucao)}Se continuar com problema, abra um novo chamado pela etiqueta do equipamento.

Atenciosamente,
Equipe de TI
""", evento='concluido', chamado=c['id'], resumo='O problema que você também relatou foi resolvido.', nome=pessoa['nome'])


def destinatarios_conclusao(c, eq, solucao, link=None):
    """Quem abriu + cada pessoa do +1 com e-mail (sem repetir endereço)."""
    msgs = [conclusao(c, eq, solucao, link)]
    vistos = {(c['email'] or '').strip().lower()}
    for p in c['mais_um']:
        email = (p['email'] or '').strip().lower()
        if email and email not in vistos:
            vistos.add(email)
            msgs.append(conclusao_mais_um(c, eq, solucao, p))
    return msgs


# ---------------------------------------------------------------- portal do colaborador (fase 02)

def link_chamado(correio, chamado_id):
    return f'{correio.url_portal}/chamado/{chamado_id}'


def filtrar(conn, correio, mensagens):
    """Marca as mensagens para quem tem conta no portal ('conta': pode receber mesmo fora de EMAIL_DOMINIOS, porque o
    e-mail já foi confirmado pelo código). Quem desligou os avisos por e-mail não recebe: a central confere as
    preferências na hora de escolher os canais (o sino e o WhatsApp continuam valendo)."""
    from ..db.repositorios import colaboradores as repo_colab
    mensagens = [m for m in mensagens if m and m[0]]
    contas = repo_colab.existentes(conn, [m[0] for m in mensagens])
    saida = []
    for m in mensagens:
        dest = m[0].strip().lower()
        if dest in contas and len(m) == 3:
            m = m.com_marca('conta') if isinstance(m, Mensagem) else (*m[:3], 'conta')
        saida.append(m)
    return saida


def codigo_acesso(email, nome, codigo, minutos):
    """4º elemento True: em EMAIL_MODO=log o corpo vai para o log (teste)."""
    return Mensagem(email, f'Seu código de acesso ao Suporte TI: {codigo}', f"""
Olá, {nome}!

Seu código para entrar no Suporte TI é:

    {codigo}

Ele vale por {minutos} minutos e só pode ser usado uma vez.
Se não foi você que pediu, ignore este e-mail: ninguém entra sem o código.

Equipe de TI
""", 'codigo', evento='codigo', urgente=True)


def _titulo(c):
    return (c.get('problema') or ((c.get('descricao') or '').splitlines() or [''])[0])[:80]


def resposta_ti(correio, c, autor, texto, precisa_de_voce=False):
    assunto = texto_configurado('precisamos_de_voce' if precisa_de_voce else 'resposta_ti', 'assunto', c)
    pedido = 'Responda pelo link abaixo para o TI continuar.' + chr(10) * 2 if precisa_de_voce else ''
    abertura = texto_configurado('resposta_ti', 'abertura', c)
    return Mensagem(c['email'], assunto, f"""
Olá, {c['nome']}!

{abertura + chr(10) * 2 if abertura else ''}{autor or 'O TI'} escreveu no seu chamado #{c['id']} ({_titulo(c)}):

"{texto}"

{pedido}Ver e responder: {link_chamado(correio, c['id'])}

Equipe de TI
""", evento='resposta', chamado=c['id'], nome=c['nome'],
                    resumo='O TI precisa de uma resposta sua.' if precisa_de_voce else 'Nova resposta do TI.')


def precisamos_de_voce(correio, c):
    return Mensagem(c['email'], texto_configurado('precisamos_de_voce', 'assunto', c), f"""
Olá, {c['nome']}!

{texto_configurado('precisamos_de_voce', 'abertura', c)}

Ver e responder: {link_chamado(correio, c['id'])}

Equipe de TI
""", evento='resposta', chamado=c['id'], resumo='O TI precisa de uma resposta sua.', nome=c['nome'])


def mensagem_para_ti(correio, c, autor, texto, reabriu=False):
    if reabriu:
        assunto = f"[Reaberto] Chamado #{c['id']}: {autor} diz que ainda não resolveu"
    else:
        assunto = f"[Resposta] Chamado #{c['id']}: {autor} respondeu"
    return Mensagem(correio.admin, assunto, f"""
{autor} ({c['email']}) escreveu no chamado #{c['id']} ({_titulo(c)}):

"{texto}"

Situação agora: {c['status']}
Abrir o chamado: {correio.url_painel}/admin/chamado/{c['id']}
""", evento='mensagem', chamado=c['id'], resumo=(f'{autor} diz que ainda não resolveu' if reabriu else f'{autor} respondeu'))


def atualizacao_aviso(correio, c, aviso, texto, pessoa):
    return Mensagem(pessoa['email'], f"Chamado #{c['id']}: atualização do TI sobre “{aviso['titulo']}”", f"""
Olá, {pessoa['nome']}!

Seu chamado #{c['id']} está ligado ao aviso “{aviso['titulo']}”. O TI publicou uma atualização:

"{texto}"

Acompanhe: {link_chamado(correio, c['id'])}

Equipe de TI
""", evento='aviso', chamado=c['id'], resumo=f"Atualização sobre “{aviso['titulo']}”", nome=pessoa['nome'])


# ---------------------------------------------------------------- contas do TI (fase 04)

def convite_equipe(u, link, horas):
    """Convite para a equipe de TI: a pessoa define a própria senha pelo link."""
    return Mensagem(u['email'], 'Convite: sua conta no HelpDesk do TI', f"""
Olá, {u['nome'].split()[0]}!

Você foi cadastrado(a) na área do TI do HelpDesk (usuário: {u['login']}).
Para definir sua senha, abra o link abaixo na rede da empresa:

    {link}

O link vale por {horas} horas e só pode ser usado uma vez.
{'Depois da senha, você vai cadastrar um app autenticador no celular (Google ou Microsoft Authenticator).'
 if u['perfil'] == 'admin' else ''}
Se você não esperava este convite, ignore este e-mail.

Equipe de TI
""", evento='conta', urgente=True)


def login_novo_admin(correio, u, ip, navegador):
    """Aviso de login de administrador vindo de um IP/navegador que ele não usou nos últimos 90 dias."""
    from datetime import datetime
    destino = u.get('email') or correio.admin
    return Mensagem(destino, f'Novo acesso de administrador ao HelpDesk: {u["login"]}', f"""
Olá, {u['nome'].split()[0]}!

Houve um login de administrador com o usuário {u['login']}:

    Quando: {datetime.now().astimezone():%d/%m/%Y %H:%M}
    IP: {ip}
    Navegador: {navegador}

Se foi você, não precisa fazer nada.
Se NÃO foi você: entre no HelpDesk, troque sua senha em "Minha conta" e encerre as outras sessões
(Minha conta > Sessões abertas). Avise a equipe de TI.

{correio.url_portal}/admin/minha-senha
""", evento='conta', urgente=True)
