"""Configurações do TI que o administrador muda pela tela (Configurações): horário comercial, feriados, política de
SLA, exigências ao concluir, causas (fase 03) e, na fase 04, categorias, textos dos e-mails, domínios de e-mail
aceitos, retenção de dados (LGPD), endereço das etiquetas e segurança (TOTP do técnico).

Valores padrão aqui; o banco guarda só o que foi mudado. Toda gravação, na mesma transação:
- auditoria (servicos/auditoria.py);
- versão da seção INTEIRA em `config_versoes` (histórico). A primeira mudança de uma seção guarda antes a versão
  "original", para dar para voltar a ela. Restaurar = gravar uma versão antiga como nova (auditado).
Algumas seções valem em memória (categorias, textos dos e-mails, domínios, endereço das etiquetas): `aplicar` as
coloca em uso; a camada web chama a cada gravação e confere de tempos em tempos se outra instância mudou algo.
"""
import ipaddress
import re
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from ..datas import agora
from ..db.repositorios import config_versoes as repo_v
from ..db.repositorios import console as repo
from . import categorias, notificacoes
from .auditoria import auditar
from .equipamentos import TIPOS as TIPOS_EQUIPAMENTO
from .sla import NOMES_PRIORIDADE, Expediente

PADROES = {
    'expediente': {'dias': [0, 1, 2, 3, 4], 'inicio': '08:00', 'fim': '18:00', 'almoco_inicio': '12:00',
                   'almoco_fim': '13:00'},
    'conclusao': {'solucao_obrigatoria': True, 'causa_obrigatoria': False},
    'causas': ['Defeito de hardware', 'Sistema / software', 'Rede / internet', 'Configuração', 'Orientação de uso',
               'Fornecedor externo', 'Outro'],
    # Segurança da área do TI (fase 04). Administrador: TOTP sempre obrigatório (não configurável).
    'seguranca': {'totp_tecnico_obrigatorio': False},
    # Fase 04. None = vale o que está no .env (EMAIL_DOMINIOS / URL_ETIQUETAS).
    'dominios': {'dominios': None},
    'etiquetas': {'url': None},
    'retencao': {'meses': 0},             # LGPD: anonimizar chamados encerrados há mais de N meses (0 = desligado)
    'categorias': {'lista': None},        # None = categorias de fábrica (servicos/categorias.py)
    'textos_email': {'textos': {}},       # {tipo: {assunto, abertura}} só do que mudou
    # Agente das máquinas (fase 05): coleta e regras dos alertas proativos (servicos/agente.py).
    'agente': {'intervalo_inventario_min': 240, 'coletar_usuario': False, 'disco_min_pct': 10, 'offline_dias': 7,
               'antivirus_dias': 3, 'chamado_disco': False, 'chamado_smart': False},
    # Ações remotas (fase 06, servicos/acoes.py): chave geral DESLIGADA de fábrica, ações desligadas uma a uma,
    # sub-redes onde o TI pode pôr IP fixo, IPs reservados, faixa do DHCP e prazo do "confirme ou volta".
    'acoes': {'ligado': False, 'desligadas': [], 'sub_redes': [], 'reservados': [], 'dhcp_inicio': '',
              'dhcp_fim': '', 'prazo_rede_s': 90},
    # Relatórios (fase 08, servicos/relatorios.py): custo de uma hora ÚTIL de equipamento parado, por tipo (centavos;
    # 0 = não informado: o relatório mostra "—") e a regra da sugestão de troca.
    'custos': {'hora_parado_centavos': {tipo: 0 for tipo in TIPOS_EQUIPAMENTO}, 'troca_min_chamados': 3,
               'troca_pct_custo': 50},
}
DIAS = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')
RE_HORA = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')
RE_DOMINIO = re.compile(r'^(?=.{3,190}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$')
RE_CHAVE_CATEGORIA = re.compile(r'^[a-z][a-z0-9_]{1,29}$')
CONFIRMACAO_ETIQUETAS = 'QUEBRAR ETIQUETAS'
RETENCAO_MAX_MESES = 240
CUSTO_HORA_MAX_CENTAVOS = 100_000 * 100  # R$ 100.000 por hora parada
RE_MILHAR = re.compile(r'^\d{1,3}(\.\d{3})+$')  # "1.500" = mil e quinhentos (sem vírgula)
TROCA_MIN_CHAMADOS = (1, 100)
TROCA_PCT_CUSTO = (1, 1000)

# Seções do histórico: rótulo na tela. As de tabela própria (feriados, sla) são fotos da tabela.
SECOES = {
    'sla': 'Prazos (SLA)', 'expediente': 'Horário comercial', 'feriados': 'Feriados',
    'conclusao': 'Ao concluir', 'causas': 'Causas', 'categorias': 'Categorias', 'textos_email': 'Textos dos e-mails',
    'dominios': 'Domínios de e-mail aceitos', 'etiquetas': 'Endereço das etiquetas', 'seguranca': 'Segurança',
    'retencao': 'Retenção de dados (LGPD)', 'agente': 'Agente das máquinas', 'acoes': 'Ações remotas',
    'custos': 'Custos e troca',
}
SENSIVEIS = frozenset({'etiquetas', 'seguranca', 'retencao', 'acoes'})  # pedem reautenticação (também para restaurar)


class Erro(Exception):
    """Configuração inválida: a mensagem vai para a tela."""


# ---------------------------------------------------------------- leitura

def obter(conn, chave):
    valor = repo.config(conn, chave)
    padrao = PADROES[chave]
    if isinstance(padrao, dict):
        return {**padrao, **(valor if isinstance(valor, dict) else {})}
    return valor if isinstance(valor, type(padrao)) and valor else padrao


def expediente(conn):
    feriados = [f['data'] for f in repo.feriados(conn)]
    try:
        return Expediente.de_config(obter(conn, 'expediente'), feriados)
    except ValueError:
        return Expediente.de_config(PADROES['expediente'], feriados)


def ler_secao(conn, secao):
    """Valor completo de uma seção, no formato do histórico."""
    if secao == 'feriados':
        return repo_v.foto_feriados(conn)
    if secao == 'sla':
        return repo_v.foto_sla(conn)
    return obter(conn, secao)


def _gravar_secao(conn, secao, valor, quem):
    if secao == 'feriados':
        repo_v.trocar_feriados(conn, valor)
    elif secao == 'sla':
        repo_v.trocar_sla(conn, valor)
    else:
        repo.salvar_config(conn, secao, valor, quem)


# ---------------------------------------------------------------- histórico

def _versionar(conn, ator, secao, acao, antes, depois, restaurada_de=None):
    """Guarda a versão nova (e, na 1ª mudança da seção, a original). Chamar na transação da mudança."""
    if not repo_v.existe(conn, secao):
        repo_v.inserir(conn, secao, antes, agora(), 'sistema', 'config.original')
    return repo_v.inserir(conn, secao, depois, agora(), ator.usuario, acao, restaurada_de)


def _salvar(conn, ator, secao, valor, acao, antes_audit=None, depois_audit=None, alvo_tipo='config', alvo_id=None):
    """Grava uma seção de chave/valor: configuração + auditoria + versão."""
    antes = ler_secao(conn, secao)
    _gravar_secao(conn, secao, valor, ator.usuario)
    depois = ler_secao(conn, secao)
    auditar(conn, ator, acao, alvo_tipo, alvo_id or secao,
            antes if antes_audit is None else antes_audit, depois if depois_audit is None else depois_audit)
    _versionar(conn, ator, secao, acao, antes, depois)


def historico(conn, secao):
    if secao not in SECOES:
        raise Erro('Seção desconhecida.')
    return repo_v.da_secao(conn, secao)


def restaurar(conn, ator, versao_id):
    """Grava a versão escolhida como a atual (nova versão; a auditoria guarda de onde veio). Devolve a seção."""
    v = repo_v.obter(conn, versao_id) if versao_id else None
    if v is None or v['secao'] not in SECOES:
        raise Erro('Versão não encontrada.')
    secao, valor = v['secao'], v['valor']
    _validar_restauracao(secao, valor)
    antes = ler_secao(conn, secao)
    if antes == valor:
        raise Erro('Essa versão já é a que está valendo.')
    _gravar_secao(conn, secao, valor, ator.usuario)
    auditar(conn, ator, 'config.restaurar', 'config', secao, {'valor': antes}, {'valor': valor, 'versao': versao_id})
    _versionar(conn, ator, secao, 'config.restaurar', antes, ler_secao(conn, secao), restaurada_de=versao_id)
    return secao


def _validar_restauracao(secao, valor):
    """A versão veio do próprio banco, mas confere o formato antes de pôr em uso (banco editado à mão)."""
    try:
        if secao == 'expediente':
            Expediente.de_config(valor)
        elif secao in ('feriados', 'sla'):
            assert isinstance(valor, list)
            for item in valor:
                if secao == 'feriados':
                    date.fromisoformat(item['data'])
                    assert isinstance(item['nome'], str)
                else:
                    assert item['prioridade'] in NOMES_PRIORIDADE
                    assert int(item['resposta_min']) > 0 and int(item['resolucao_min']) > 0
        elif secao == 'causas':
            assert isinstance(valor, list) and valor
        else:
            assert isinstance(valor, dict)
            if secao == 'etiquetas' and valor.get('url'):
                _validar_url(valor['url'])
            if secao == 'dominios' and valor.get('dominios') is not None:
                assert all(RE_DOMINIO.match(d) for d in valor['dominios'])
            if secao == 'custos':
                _validar_custos(valor)
    except (AssertionError, KeyError, TypeError, ValueError, Erro):
        raise Erro('Essa versão está num formato inválido e não pode ser restaurada.') from None


# ---------------------------------------------------------------- fase 03: horário, conclusão, causas, feriados, SLA

def salvar_expediente(conn, ator, form):
    dias = sorted({int(d) for d in form.getlist('dias') if len(d) == 1 and d in '0123456'})
    valor = {'dias': dias, 'inicio': form.get('inicio', ''), 'fim': form.get('fim', ''),
             'almoco_inicio': form.get('almoco_inicio', '') or None, 'almoco_fim': form.get('almoco_fim', '') or None}
    if not dias:
        raise Erro('Marque pelo menos um dia de expediente.')
    for campo in ('inicio', 'fim', 'almoco_inicio', 'almoco_fim'):
        if valor[campo] is not None and not RE_HORA.match(valor[campo]):
            raise Erro('Use o formato de hora 08:00.')
    try:
        Expediente.de_config(valor)
    except ValueError as erro:
        raise Erro(str(erro) or 'Horário inválido.') from None
    if bool(valor['almoco_inicio']) != bool(valor['almoco_fim']):
        raise Erro('Preencha início e fim do almoço (ou deixe os dois vazios).')
    _salvar(conn, ator, 'expediente', valor, 'config.expediente')


def salvar_conclusao(conn, ator, solucao_obrigatoria, causa_obrigatoria):
    valor = {'solucao_obrigatoria': bool(solucao_obrigatoria), 'causa_obrigatoria': bool(causa_obrigatoria)}
    _salvar(conn, ator, 'conclusao', valor, 'config.conclusao')


def salvar_causas(conn, ator, texto):
    causas = list(dict.fromkeys(' '.join(linha.split())[:60] for linha in (texto or '').splitlines() if linha.strip()))
    if not causas:
        raise Erro('Deixe pelo menos uma causa (uma por linha).')
    antes = obter(conn, 'causas')
    _salvar(conn, ator, 'causas', causas[:30], 'config.causas', {'causas': antes}, {'causas': causas[:30]})


def adicionar_feriado(conn, ator, data_txt, nome):
    nome = ' '.join((nome or '').split())[:60]
    try:
        dia = date.fromisoformat((data_txt or '').strip())
    except ValueError:
        raise Erro('Escolha a data do feriado.') from None
    if not nome:
        raise Erro('Dê um nome ao feriado (ex.: Natal).')
    antes = ler_secao(conn, 'feriados')
    repo.salvar_feriado(conn, dia.isoformat(), nome)
    auditar(conn, ator, 'config.feriado', 'feriado', dia.isoformat(), None, {'nome': nome})
    _versionar(conn, ator, 'feriados', 'config.feriado', antes, ler_secao(conn, 'feriados'))


def remover_feriado(conn, ator, data_txt):
    antes = ler_secao(conn, 'feriados')
    if repo.excluir_feriado(conn, (data_txt or '')[:10]):
        auditar(conn, ator, 'config.feriado_remover', 'feriado', data_txt[:10], {'existia': True}, None)
        _versionar(conn, ator, 'feriados', 'config.feriado_remover', antes, ler_secao(conn, 'feriados'))
        return True
    return False


def minutos_de(texto):
    """Prazo em minutos úteis: '30min', '4h', '1h30' ou só o número (minutos)."""
    t = (texto or '').strip().lower().replace(' ', '')
    m = re.fullmatch(r'(?:(\d{1,4})h)?(?:(\d{1,5})(?:min)?)?', t)
    if not t or not m or not (m.group(1) or m.group(2)):
        raise Erro(f'Prazo inválido: “{texto}”. Use 30min, 4h ou 1h30.')
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def salvar_politica(conn, ator, prioridade, categoria, resposta, resolucao):
    if prioridade not in NOMES_PRIORIDADE:
        raise Erro('Prioridade inválida.')
    categoria = categoria if categoria in categorias.CATEGORIAS else ''
    resp, resol = minutos_de(resposta), minutos_de(resolucao)
    if resp <= 0 or resol <= 0:
        raise Erro('Os prazos precisam ser maiores que zero.')
    if resol < resp:
        raise Erro('O prazo de resolução não pode ser menor que o de primeira resposta.')
    antes = ler_secao(conn, 'sla')
    repo.salvar_politica(conn, prioridade, categoria, resp, resol)
    auditar(conn, ator, 'config.sla', 'sla', f'{prioridade}/{categoria or "*"}', None,
            {'resposta_min': resp, 'resolucao_min': resol})
    _versionar(conn, ator, 'sla', 'config.sla', antes, ler_secao(conn, 'sla'))


def remover_politica(conn, ator, politica_id):
    antes = ler_secao(conn, 'sla')
    if repo.excluir_politica(conn, politica_id):
        auditar(conn, ator, 'config.sla_remover', 'sla', politica_id, {'existia': True}, None)
        _versionar(conn, ator, 'sla', 'config.sla_remover', antes, ler_secao(conn, 'sla'))
        return True
    return False


def em_texto(minutos):
    h, m = divmod(int(minutos), 60)
    if not h:
        return f'{m}min'
    return f'{h}h' + (f'{m:02d}' if m else '')


# ---------------------------------------------------------------- fase 04: categorias

def salvar_categorias(conn, ator, form):
    """Formulário com linhas chave[], rotulo[], icone[], dica[] e ativa (lista das chaves marcadas). Linha nova:
    chave em branco (vem do rótulo). Categorias de fábrica não somem (só desativam); 'Outro' fica sempre ativa."""
    chaves, rotulos = form.getlist('chave'), form.getlist('rotulo')
    icones, dicas = form.getlist('icone'), form.getlist('dica')
    ativas = set(form.getlist('ativa'))
    if not (len(chaves) == len(rotulos) == len(icones) == len(dicas)):
        raise Erro('Formulário incompleto. Recarregue a página e tente de novo.')
    lista, vistas = [], set()
    for chave, rotulo, icone, dica in zip(chaves, rotulos, icones, dicas, strict=True):
        rotulo = ' '.join((rotulo or '').split())[:40]
        dica = ' '.join((dica or '').split())[:120]
        chave = (chave or '').strip()
        nova = not chave
        if nova:  # linha nova (entra ativa)
            if not rotulo:
                continue
            chave = _chave_de(rotulo, vistas | set(categorias.CATEGORIAS))
        elif chave not in categorias.CATEGORIAS:
            raise Erro('Categoria desconhecida. Recarregue a página.')
        if not rotulo:
            raise Erro('Toda categoria precisa de um nome.')
        if icone not in categorias.ICONES:
            raise Erro('Escolha um ícone da lista.')
        if chave in vistas:
            raise Erro('Categoria repetida.')
        vistas.add(chave)
        ativa = nova or chave in ativas or chave == categorias.PADRAO
        lista.append({'chave': chave, 'rotulo': rotulo, 'icone': icone, 'dica': dica, 'ativa': ativa})
    faltando = [c for c in categorias.PADROES if c not in vistas]
    if faltando:
        raise Erro('As categorias de fábrica não podem ser apagadas (desative em vez disso).')
    if len(lista) > 40:
        raise Erro('Categorias demais (máximo 40).')
    if not any(c['ativa'] for c in lista if c['chave'] != categorias.PADRAO):
        raise Erro('Deixe pelo menos uma categoria ativa além de “Outro”.')
    _salvar(conn, ator, 'categorias', {'lista': lista}, 'config.categorias')
    categorias.carregar(lista)


def _chave_de(rotulo, usadas):
    import unicodedata
    base = ''.join(c for c in unicodedata.normalize('NFKD', rotulo.lower()) if not unicodedata.combining(c))
    base = re.sub(r'[^a-z0-9]+', '_', base).strip('_')[:24] or 'categoria'
    if not base[0].isalpha():
        base = 'c_' + base
    chave, n = base, 2
    while chave in usadas or not RE_CHAVE_CATEGORIA.match(chave):
        chave = f'{base[:24]}_{n}'
        n += 1
    return chave


# ---------------------------------------------------------------- fase 04: textos dos e-mails

def salvar_textos_email(conn, ator, form):
    """Assunto e abertura de cada e-mail ao colaborador. Igual ao padrão = não guarda (segue o padrão)."""
    textos = {}
    for tipo, padrao in notificacoes.TEXTOS_PADRAO.items():
        campos = {}
        for campo, limite in (('assunto', 150), ('abertura', 1000)):
            valor = (form.get(f'{tipo}__{campo}') or '').replace('\r\n', '\n').strip()
            if campo == 'assunto':
                if '\n' in valor:
                    raise Erro(f'{padrao["rotulo"]}: o assunto tem de ficar numa linha só.')
                if not valor:
                    raise Erro(f'{padrao["rotulo"]}: o assunto não pode ficar vazio.')
            if len(valor) > limite:
                raise Erro(f'{padrao["rotulo"]}: texto longo demais (máximo {limite} caracteres).')
            problema = notificacoes.problema_modelo(valor)
            if problema:
                raise Erro(f'{padrao["rotulo"]}: {problema}')
            if valor != padrao[campo]:
                campos[campo] = valor
        if campos:
            textos[tipo] = campos
    _salvar(conn, ator, 'textos_email', {'textos': textos}, 'config.textos_email')
    notificacoes.definir_textos(textos)


# ---------------------------------------------------------------- fase 04: domínios, etiquetas, retenção, segurança

def salvar_dominios(conn, ator, texto, usar_env=False):
    if usar_env:
        valor = {'dominios': None}
    else:
        dominios = list(dict.fromkeys(d.strip().lower().lstrip('@') for d in re.split(r'[\s,;]+', texto or '')
                                      if d.strip()))
        if not dominios:
            raise Erro('Informe pelo menos um domínio (ex.: empresa.exemplo). Sem domínio, qualquer endereço '
                       'receberia e-mail do HelpDesk.')
        invalidos = [d for d in dominios if not RE_DOMINIO.match(d)]
        if invalidos:
            raise Erro(f'Domínio inválido: {invalidos[0]}')
        valor = {'dominios': dominios[:20]}
    _salvar(conn, ator, 'dominios', valor, 'config.dominios')


def _validar_url(url):
    url = (url or '').strip().rstrip('/')
    partes = urlsplit(url)
    if (partes.scheme not in ('http', 'https') or not partes.hostname or partes.query or partes.fragment
            or partes.path or partes.username or partes.password or any(c in url for c in ' "\'<>\\')):
        raise Erro('Endereço inválido. Use só o começo do endereço, ex.: http://198.51.100.10 ou '
                   'https://suporte.empresa.exemplo (sem / no fim nem caminho).')
    try:
        ipaddress.ip_address(partes.hostname)
    except ValueError:
        if not RE_DOMINIO.match(partes.hostname) and partes.hostname != 'localhost':
            raise Erro('Endereço inválido: nome do servidor estranho.') from None
    return url


def salvar_etiquetas(conn, ator, url, confirmacao, usar_env=False):
    """Endereço que vai nos QR Codes e tags NFC. Mudar QUEBRA as etiquetas já impressas: exige confirmação digitada."""
    if (confirmacao or '').strip().upper() != CONFIRMACAO_ETIQUETAS:
        raise Erro(f'Para confirmar, digite {CONFIRMACAO_ETIQUETAS} no campo de confirmação.')
    valor = {'url': None} if usar_env else {'url': _validar_url(url)}
    _salvar(conn, ator, 'etiquetas', valor, 'config.etiquetas')


def salvar_retencao(conn, ator, meses):
    try:
        meses = int(str(meses or '0').strip())
    except ValueError:
        raise Erro('Informe o número de meses (0 = não anonimizar).') from None
    if meses < 0 or meses > RETENCAO_MAX_MESES:
        raise Erro(f'Use de 0 a {RETENCAO_MAX_MESES} meses.')
    if 0 < meses < 6:
        raise Erro('Menos de 6 meses atrapalha os relatórios e reaberturas. Use 6 ou mais (ou 0 para desligar).')
    _salvar(conn, ator, 'retencao', {'meses': meses}, 'config.retencao')


def salvar_seguranca(conn, ator, totp_tecnico_obrigatorio):
    _salvar(conn, ator, 'seguranca', {'totp_tecnico_obrigatorio': bool(totp_tecnico_obrigatorio)},
            'config.seguranca')


def salvar_agente(conn, ator, form):
    """Coleta e alertas do agente (fase 05). `form`: dict/MultiDict da tela."""
    def numero(chave, minimo, maximo, nome):
        try:
            n = int(str(form.get(chave) or '').strip())
        except ValueError:
            raise Erro(f'{nome}: informe um número.') from None
        if not minimo <= n <= maximo:
            raise Erro(f'{nome}: use de {minimo} a {maximo}.')
        return n
    valor = {
        'intervalo_inventario_min': numero('intervalo_inventario_min', 30, 24 * 60, 'Inventário completo a cada'),
        'coletar_usuario': form.get('coletar_usuario') == '1',
        'disco_min_pct': numero('disco_min_pct', 1, 50, 'Disco quase cheio abaixo de'),
        'offline_dias': numero('offline_dias', 1, 90, 'Sem contato há mais de'),
        'antivirus_dias': numero('antivirus_dias', 1, 30, 'Definições do antivírus com mais de'),
        'chamado_disco': form.get('chamado_disco') == '1',
        'chamado_smart': form.get('chamado_smart') == '1',
    }
    _salvar(conn, ator, 'agente', valor, 'config.agente')


# ---------------------------------------------------------------- fase 08: custos e troca (relatórios)

def reais_para_centavos(texto):
    """'30', '30,50', 'R$ 1.234,56' ou '1234.5' -> centavos (int). Vazio = 0. Inválido ou negativo: Erro."""
    t = (texto or '').strip().replace('R$', '').replace(' ', '')
    if not t:
        return 0
    if ',' in t or RE_MILHAR.match(t):  # formato brasileiro: ponto de milhar ("1.500") e vírgula decimal
        t = t.replace('.', '').replace(',', '.')
    try:
        valor = Decimal(t)
    except InvalidOperation:
        raise Erro(f'Valor inválido: “{texto}”. Use o formato 30,00.') from None
    if not valor.is_finite() or valor < 0 or valor > CUSTO_HORA_MAX_CENTAVOS // 100:  # antes do × 100 (1e999999 estoura)
        raise Erro(f'Valor inválido: “{texto}”. Use um valor de 0 a R$ 100.000.')
    return int((valor * 100).quantize(Decimal('1')))


def centavos_para_reais(centavos):
    """3050 -> '30,50' (para o campo do formulário)."""
    return f'{int(centavos or 0) / 100:.2f}'.replace('.', ',')


def _validar_custos(valor):
    horas = valor['hora_parado_centavos']
    assert isinstance(horas, dict)
    for tipo, centavos in horas.items():
        assert isinstance(tipo, str) and isinstance(centavos, int) and 0 <= centavos <= CUSTO_HORA_MAX_CENTAVOS
    assert TROCA_MIN_CHAMADOS[0] <= int(valor['troca_min_chamados']) <= TROCA_MIN_CHAMADOS[1]
    assert TROCA_PCT_CUSTO[0] <= int(valor['troca_pct_custo']) <= TROCA_PCT_CUSTO[1]


def salvar_custos(conn, ator, form):
    """Custo da hora útil parada por tipo de equipamento (campos custo_<tipo>, em R$) e a regra da sugestão de
    troca (troca_min_chamados, troca_pct_custo). `form`: dict/MultiDict da tela."""
    horas = {}
    for tipo, info in TIPOS_EQUIPAMENTO.items():
        centavos = reais_para_centavos(form.get(f'custo_{tipo}'))
        if centavos > CUSTO_HORA_MAX_CENTAVOS:
            raise Erro(f'{info["rotulo"]}: use de R$ 0 a R$ 100.000 por hora.')
        horas[tipo] = centavos

    def inteiro(chave, faixa, nome):
        try:
            n = int(str(form.get(chave) or '').strip())
        except ValueError:
            raise Erro(f'{nome}: informe um número inteiro.') from None
        if not faixa[0] <= n <= faixa[1]:
            raise Erro(f'{nome}: use de {faixa[0]} a {faixa[1]}.')
        return n
    valor = {'hora_parado_centavos': horas,
             'troca_min_chamados': inteiro('troca_min_chamados', TROCA_MIN_CHAMADOS, 'Chamados para sugerir troca'),
             'troca_pct_custo': inteiro('troca_pct_custo', TROCA_PCT_CUSTO, 'Custo parado (% do valor de compra)')}
    _salvar(conn, ator, 'custos', valor, 'config.custos')


# ---------------------------------------------------------------- valores em memória

def aplicar(conn, estado):
    """Põe em uso o que vive em memória: categorias, textos dos e-mails, domínios aceitos e endereço das
    etiquetas. `estado`: app.extensions['helpdesk'] (config, correio). Guarda a Config original (do .env) em
    `estado.config_env` na primeira vez, para voltar a ela quando a tela escolher "usar o do .env"."""
    base = getattr(estado, 'config_env', None)
    if base is None:
        base = estado.config_env = estado.config
    categorias.carregar(obter(conn, 'categorias')['lista'])
    notificacoes.definir_textos(obter(conn, 'textos_email')['textos'])
    dominios = obter(conn, 'dominios')['dominios']
    url = obter(conn, 'etiquetas')['url']
    try:
        url = _validar_url(url) if url else None
    except Erro:
        url = None
    ordem = tuple(dominios) if dominios else base.email_dominios_ordem
    novo = replace(base, url_etiquetas=url or base.url_etiquetas, email_dominios=frozenset(ordem),
                   email_dominios_ordem=ordem)
    if novo != estado.config:
        estado.config = novo
    estado.correio.dominios = set(novo.email_dominios)
    estado.correio.url_portal = novo.url_etiquetas
    estado.config_versao = repo_v.ultima_id(conn)


def mudou_desde(conn, versao):
    return repo_v.ultima_id(conn) != versao
