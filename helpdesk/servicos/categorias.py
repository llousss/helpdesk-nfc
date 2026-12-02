"""Categorias do chamado (passo 1 do "Abrir chamado") e a previsão de atendimento mostrada ao colaborador.

A previsão é PROVISÓRIA: horas corridas por categoria a partir da abertura. A fase 03 troca por política de SLA
de verdade (prioridade, horário comercial, feriados, pausa em "Aguardando colaborador"); a tela não muda.

Fase 04: o administrador edita rótulo, ícone, dica e "ativa" e cria categorias novas (Configurações). PADROES são as
de fábrica; `carregar` monta `CATEGORIAS` (padrões + o que foi salvo) e troca a referência do módulo de uma vez só
(os chamadores leem `categorias.CATEGORIAS`/rotulo/icone/lista na hora da chamada). Categoria desativada some do
"Abrir chamado" e das listas de escolha, mas continua com nome e ícone nos chamados antigos.
"""
from datetime import timedelta

from ..datas import ler_data

# chave: (rótulo, ícone do Bootstrap Icons, tipos de equipamento sugeridos no passo 2, horas da previsão, dica)
# tipos None = qualquer equipamento; () = não pergunta equipamento (pode escolher pelo código)
PADROES = {
    'computador': ('Computador', 'pc-display', ('computador', 'notebook', 'monitor'), 24,
                   'Ex.: não liga, está lento, a tela fica preta'),
    'impressora': ('Impressora', 'printer', ('impressora',), 24, 'Ex.: não imprime, papel atolado, sem toner'),
    'internet': ('Internet / Wi-Fi', 'wifi', ('rede', 'computador', 'notebook'), 8,
                 'Ex.: sem internet, Wi-Fi não conecta, rede lenta'),
    'sistemas': ('Sistemas / ERP', 'window-stack', ('computador', 'notebook'), 8,
                 'Ex.: ERP não abre, erro ao emitir, tela travada (diga qual tela)'),
    'email': ('E-mail', 'envelope', ('computador', 'notebook'), 8, 'Ex.: não recebo e-mails, caixa cheia, não envia'),
    'telefone': ('Telefone', 'telephone', ('telefone',), 24, 'Ex.: sem linha, ramal não toca, chiado'),
    'acesso': ('Acesso / senha', 'key', (), 4, 'Ex.: senha bloqueada, preciso de acesso a uma pasta ou sistema'),
    'outro': ('Outro', 'three-dots', None, 24, 'Conte o que aconteceu e desde quando'),
}
PADRAO = 'outro'
CATEGORIAS = dict(PADROES)
INATIVAS = frozenset()
# Ícones que a tela oferece (Bootstrap Icons locais).
ICONES = ('pc-display', 'laptop', 'display', 'printer', 'wifi', 'router', 'hdd-network', 'window-stack', 'envelope',
          'telephone', 'phone', 'tablet', 'headset', 'mouse', 'keyboard', 'usb-drive', 'camera-video', 'key',
          'shield-lock', 'cloud', 'database', 'server', 'cpu', 'file-earmark-text', 'cart', 'truck', 'box-seam',
          'person-badge', 'people', 'building', 'tools', 'gear', 'bug', 'lightbulb', 'question-circle',
          'exclamation-triangle', 'three-dots')

# tipo do equipamento (etiqueta) -> categoria do chamado
POR_TIPO = {'impressora': 'impressora', 'computador': 'computador', 'notebook': 'computador',
            'monitor': 'computador', 'telefone': 'telefone', 'rede': 'internet'}


def valida(chave):
    return chave if chave in CATEGORIAS else PADRAO


def rotulo(chave):
    return CATEGORIAS.get(chave or '', CATEGORIAS[PADRAO])[0] if chave else 'Sem categoria'


def icone(chave):
    return CATEGORIAS.get(chave or '', CATEGORIAS[PADRAO])[1]


def tipos_sugeridos(chave):
    return CATEGORIAS[valida(chave)][2]


def da_etiqueta(tipo_equipamento):
    return POR_TIPO.get(tipo_equipamento, PADRAO)


def previsao(c):
    """Data/hora (UTC, com fuso) prevista para resolver; None se o chamado já foi resolvido."""
    if c['status'] == 'Concluído':
        return None
    inicio = ler_data(c['data_hora'])
    if not inicio:
        return None
    horas = CATEGORIAS.get(c.get('categoria') or '', CATEGORIAS[PADRAO])[3]
    return inicio + timedelta(hours=horas)


def lista(incluir_inativas=False):
    return [{'chave': k, 'rotulo': v[0], 'icone': v[1], 'dica': v[4], 'ativa': k not in INATIVAS}
            for k, v in CATEGORIAS.items() if incluir_inativas or k not in INATIVAS]


def para_salvar():
    """Lista completa (com as inativas), no formato guardado nas configurações."""
    return [{'chave': c['chave'], 'rotulo': c['rotulo'], 'icone': c['icone'], 'dica': c['dica'], 'ativa': c['ativa']}
            for c in lista(incluir_inativas=True)]


def carregar(salvas):
    """Monta CATEGORIAS a partir dos padrões + a lista salva (None/vazia = só os padrões). Itens inválidos são
    ignorados (o serviço de configurações valida antes de gravar)."""
    global CATEGORIAS, INATIVAS
    novas, inativas = {}, set()
    for item in salvas if isinstance(salvas, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get('chave'), str) or not item.get('rotulo'):
            continue
        chave = item['chave']
        base = PADROES.get(chave, (None, 'three-dots', None, 24, ''))
        icone = item.get('icone') if item.get('icone') in ICONES else base[1]
        novas[chave] = (str(item['rotulo'])[:40], icone, base[2], base[3], str(item.get('dica') or '')[:120])
        if not item.get('ativa', True) and chave != PADRAO:
            inativas.add(chave)
    for chave, valor in PADROES.items():  # categoria de fábrica nunca some (chamados antigos usam a chave)
        novas.setdefault(chave, valor)
    CATEGORIAS, INATIVAS = novas, frozenset(inativas)


def redefinir():
    carregar(None)
