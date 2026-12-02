"""Preferências de notificação por pessoa (fase 07): o que receber, por qual canal, e o horário de silêncio.

Guardadas em JSON na coluna `notif_prefs` (colaboradores e usuarios); NULL = padrão. Formato:
    {"eventos": {"resposta": ["email", "wpp", "interno"], ...}, "silencio": ["22:00", "07:00"], "resumo_diario": false}

Colaborador: as chaves gerais da tela (`notif_email`, `notif_wpp` + telefone) continuam valendo como "liga/desliga" do
canal; a tabela por evento só refina. O código de acesso e os e-mails de conta (convite, login novo de administrador)
não passam por aqui: sempre saem.
TI: o sino é por pessoa; o e-mail da caixa do TI (EMAIL_ADMIN) continua recebendo o mesmo de antes (é da equipe, não de
uma pessoa). O resumo diário vai para o e-mail da própria conta, só para quem ligar.
"""
import json
import re
from datetime import datetime, time

CANAIS_COLAB = ('email', 'wpp', 'interno')
CANAIS_TI = ('email', 'interno')
NOMES_CANAL = {'email': 'E-mail', 'wpp': 'WhatsApp', 'interno': 'Sino'}

# evento -> (rótulo, explicação, canais padrão)
EVENTOS_COLAB = {
    'recebido': ('Chamado recebido', 'Confirmação logo depois de abrir.', ('email', 'interno')),
    'andamento': ('Em atendimento', 'Um técnico começou a cuidar.', ('email', 'interno')),
    'resposta': ('Resposta do TI', 'Mensagem nova ou “precisamos de você”.', ('email', 'wpp', 'interno')),
    'concluido': ('Resolvido', 'O TI terminou: confirme ou reabra.', ('email', 'wpp', 'interno')),
    'aviso': ('Incidente', 'Atualização de um problema geral ligado ao seu chamado.', ('email', 'interno')),
}
EVENTOS_TI = {
    'novo': ('Chamado novo', 'Alguém abriu um chamado.', ('interno',)),
    'mensagem': ('Resposta do colaborador', 'Nos chamados que você atende ou segue (ou sem responsável).',
                 ('interno',)),
    'mais_um': ('Várias pessoas afetadas', 'Chamado chegou a 3 pessoas com o mesmo problema.', ('interno',)),
    'sla': ('Prazo (SLA)', 'Chamado perto de estourar ou já fora do prazo.', ('interno',)),
}
# Avisos que sempre saem (não aparecem na tela de preferências)
SEMPRE = {'codigo', 'conta'}

_HORA = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')


def _ler(bruto):
    if not bruto:
        return {}
    try:
        d = json.loads(bruto)
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def efetivas(bruto, eventos, canais):
    """Preferências completas (padrão + o que a pessoa salvou), sempre válidas."""
    d = _ler(bruto)
    salvos = d.get('eventos') if isinstance(d.get('eventos'), dict) else {}
    ev = {}
    for chave, (_, _, padrao) in eventos.items():
        lista = salvos.get(chave)
        ev[chave] = ([c for c in lista if c in canais] if isinstance(lista, list) else list(padrao))
    silencio = d.get('silencio')
    if not (isinstance(silencio, list) and len(silencio) == 2 and all(isinstance(h, str) and _HORA.match(h)
                                                                       for h in silencio)):
        silencio = None
    return {'eventos': ev, 'silencio': silencio, 'resumo_diario': bool(d.get('resumo_diario'))}


def colab(bruto):
    return efetivas(bruto, EVENTOS_COLAB, CANAIS_COLAB)


def ti(bruto):
    return efetivas(bruto, EVENTOS_TI, CANAIS_TI)


def do_formulario(form, eventos, canais, com_resumo=False):
    """Formulário da tela (checkbox `ev_<evento>_<canal>`, `silencio_ligado`, `silencio_de`, `silencio_ate`) -> JSON.
    Levanta ValueError com a mensagem para a tela."""
    ev = {chave: [c for c in canais if form.get(f'ev_{chave}_{c}') == '1'] for chave in eventos}
    silencio = None
    if form.get('silencio_ligado') == '1':
        de, ate = (form.get('silencio_de') or '').strip(), (form.get('silencio_ate') or '').strip()
        if not (_HORA.match(de) and _HORA.match(ate)) or de == ate:
            raise ValueError('Horário de silêncio inválido: use horas como 22:00 e 07:00, diferentes entre si.')
        silencio = [de, ate]
    d = {'eventos': ev, 'silencio': silencio}
    if com_resumo:
        d['resumo_diario'] = form.get('resumo_diario') == '1'
    return json.dumps(d, ensure_ascii=False)


def _hora(texto):
    h, m = texto.split(':')
    return time(int(h), int(m))


def em_silencio(silencio, quando=None):
    """True se `quando` (local) cai no horário de silêncio. Aceita faixa que vira a noite (22:00–07:00)."""
    if not silencio:
        return False
    agora = (quando or datetime.now().astimezone()).time().replace(second=0, microsecond=0)
    de, ate = _hora(silencio[0]), _hora(silencio[1])
    return de <= agora < ate if de < ate else (agora >= de or agora < ate)


def fim_do_silencio(silencio, quando=None):
    """Próximo horário local em que o silêncio acaba (datetime com fuso)."""
    from datetime import timedelta
    agora = quando or datetime.now().astimezone()
    ate = _hora(silencio[1])
    fim = agora.replace(hour=ate.hour, minute=ate.minute, second=0, microsecond=0)
    if fim <= agora:
        fim += timedelta(days=1)
    return fim
