"""Inventário completo (fase 03): dados de compra, anexos do equipamento, histórico de movimentação, manutenção
preventiva com lembrete e controle de suprimentos (estoque, consumo por impressora, estoque baixo).

O e-mail agrupado do TI (servicos/alertas.py) chama `alertas_pendentes`, que devolve só o que ainda não foi avisado.
"""
import calendar
import os
import re
import secrets
from datetime import date, timedelta

from ..datas import ha
from ..db.repositorios import equipamentos as repo_eq
from ..db.repositorios import inventario as repo
from . import anexos as svc_anexos
from .auditoria import auditar

LIMITES_EXTRA = {'patrimonio': 40, 'fornecedor': 80, 'nota_fiscal': 40}
CAMPOS_MOVIMENTO = ('setor', 'responsavel', 'local')
NOMES_CAMPO = {'setor': 'Setor', 'responsavel': 'Responsável', 'local': 'Local'}
ANEXO_MAX_BYTES = 15 * 1024 * 1024
ANEXOS_MAX_POR_ENVIO = 5
DIAS_AVISO_PREVENTIVA = 7
CUSTO_MAX_CENTAVOS = 10_000_000_00  # R$ 10 milhões: acima disso é erro de digitação


class Erro(Exception):
    """Pedido inválido: a mensagem vai para a tela."""


# ---------------------------------------------------------------- campos novos do equipamento

def interpretar_custo(texto):
    """'R$ 1.234,56', '1234,56', '1234.56' ou '1.234' -> (centavos | None, erro | None)."""
    t = (texto or '').strip().replace('R$', '').replace(' ', '').replace('\xa0', '')
    if not t:
        return None, None
    if ',' in t:
        t = t.replace('.', '').replace(',', '.')
    elif t.count('.') == 1 and len(t.rsplit('.', 1)[1]) in (1, 2):
        pass  # 1234.56: ponto decimal
    else:
        t = t.replace('.', '')  # 1.234 ou 1.234.567: separador de milhar
    if not re.fullmatch(r'\d+(\.\d{1,2})?', t):
        return None, f'custo "{texto.strip()[:20]}" não entendido (use 1.234,56)'
    inteiro, _, dec = t.partition('.')
    centavos = int(inteiro) * 100 + int((dec + '00')[:2])
    if centavos > CUSTO_MAX_CENTAVOS:
        return None, 'custo alto demais (confira os zeros)'
    return centavos, None


def reais(centavos, simbolo=True):
    """12345 -> 'R$ 123,45' (sem símbolo: '123,45', formato do formulário e do CSV)."""
    if centavos is None or centavos == '':
        return ''
    inteiro, cent = divmod(int(centavos), 100)
    texto = f'{inteiro:,}'.replace(',', '.') + f',{cent:02d}'
    return ('R$ ' + texto) if simbolo else texto


def validar_extras(form, interpretar_data):
    """Patrimônio, fornecedor, NF, custo, data de compra e vida útil (formulário ou linha do CSV). -> (dados, erros).
    `interpretar_data` vem de servicos/equipamentos (mesmo formato de data da garantia)."""
    dados, erros = {}, []
    for campo, limite in LIMITES_EXTRA.items():
        dados[campo] = ' '.join(str(form.get(campo) or '').split())[:limite]
    dados['custo_centavos'], erro = interpretar_custo(str(form.get('custo') or ''))
    if erro:
        erros.append('Custo: ' + erro + '.')
    dados['data_compra'], erro = interpretar_data(form.get('data_compra'))
    if erro:
        erros.append('Data de compra: ' + erro + '.')
    elif dados['data_compra'] and dados['data_compra'] > date.today().isoformat():
        erros.append('Data de compra: está no futuro.')
    vida = str(form.get('vida_util_meses') or '').strip()
    dados['vida_util_meses'] = None
    if vida:
        if not vida.isdigit() or not 1 <= int(vida) <= 600:
            erros.append('Vida útil: informe em meses, de 1 a 600 (ex.: 60 = 5 anos).')
        else:
            dados['vida_util_meses'] = int(vida)
    return dados, erros


def somar_meses(dia, meses):
    ano, mes = divmod(dia.month - 1 + meses, 12)
    ano, mes = dia.year + ano, mes + 1
    return date(ano, mes, min(dia.day, calendar.monthrange(ano, mes)[1]))


def fim_vida_util(eq):
    """Data em que a vida útil acaba (date) ou None se faltar compra ou vida útil."""
    try:
        compra = date.fromisoformat(eq['data_compra']) if eq['data_compra'] else None
    except (ValueError, TypeError):
        return None
    if not compra or not eq['vida_util_meses']:
        return None
    return somar_meses(compra, int(eq['vida_util_meses']))


def registrar_movimentos(conn, ator, codigo, antes, depois):
    """Grava no histórico de movimentação o que mudou em setor, responsável ou local. -> nº de mudanças.
    `depois` pode ter só parte dos campos (importação CSV): campo ausente não conta como mudança."""
    n = 0
    for campo in CAMPOS_MOVIMENTO:
        if campo not in depois:
            continue
        de, para = (antes.get(campo) or None), (depois.get(campo) or None)
        if de != para:
            repo.inserir_movimento(conn, codigo, campo, de, para, ator.nome or ator.usuario)
            n += 1
    return n


# ---------------------------------------------------------------- anexos do equipamento

def _tipo_anexo(cabeca):
    if cabeca.startswith(b'%PDF-'):
        return 'pdf', 'pdf'
    ext = svc_anexos.tipo_imagem(cabeca)
    return ('imagem', ext) if ext else (None, None)


def salvar_anexos(conn, ator, codigo, arquivos, pasta):
    """Nota fiscal, fotos, laudos (PDF ou imagem, conferidos pelo conteúdo). Tudo ou nada. -> nº de arquivos."""
    arquivos = [a for a in (arquivos or []) if a and a.filename]
    if not arquivos:
        raise Erro('Escolha o arquivo (PDF da nota fiscal ou foto).')
    if len(arquivos) > ANEXOS_MAX_POR_ENVIO:
        raise Erro(f'Envie no máximo {ANEXOS_MAX_POR_ENVIO} arquivos de cada vez.')
    lidos = []
    for arq in arquivos:
        dados = arq.read(ANEXO_MAX_BYTES + 1)
        rotulo = svc_anexos.nome_original(arq.filename)
        if len(dados) > ANEXO_MAX_BYTES:
            raise Erro(f'“{rotulo}” passou de {ANEXO_MAX_BYTES // 2**20} MB.')
        tipo, ext = _tipo_anexo(dados[:16])
        if not tipo:
            raise Erro(f'“{rotulo}” não é PDF nem imagem (aceitos: PDF, JPG, PNG, WEBP, GIF, HEIC).')
        lidos.append((rotulo, tipo, ext, dados))
    gravados = []
    try:
        for rotulo, tipo, ext, dados in lidos:
            nome = f'EQP_{secrets.token_hex(16)}.{ext}'
            with open(os.path.join(pasta, nome), 'xb') as f:
                f.write(dados)
            gravados.append(nome)
            anexo_id = repo.inserir_anexo(conn, codigo, nome, rotulo, len(dados), tipo, ator.usuario)
            auditar(conn, ator, 'equipamento.anexo', 'equipamento', codigo, None,
                    {'anexo': anexo_id, 'nome': rotulo, 'tipo': tipo})
    except Exception:
        for nome in gravados:
            try:
                os.remove(os.path.join(pasta, nome))
            except OSError:
                pass
        raise
    return len(lidos)


def excluir_anexo(conn, ator, codigo, anexo_id):
    """Exclusão lógica (o arquivo fica na pasta para a auditoria). -> bool."""
    a = repo.anexo(conn, codigo, anexo_id)
    if not a:
        return False
    repo.excluir_anexo(conn, anexo_id, ator.usuario)
    auditar(conn, ator, 'equipamento.anexo_excluir', 'equipamento', codigo,
            {'anexo': anexo_id, 'nome': a['nome_original'], 'arquivo': a['arquivo']}, {'excluido': True})
    return True


# ---------------------------------------------------------------- manutenção preventiva

def _dia(valor):
    try:
        return date.fromisoformat(str(valor)[:10])
    except (ValueError, TypeError):
        return None


def situacao_plano(p, hoje=None):
    """Acrescenta 'proxima' (date), 'dias' (até a próxima; negativo = atrasada) e 'situacao' ('em_dia' | 'vence' |
    'vencida') ao plano."""
    hoje = hoje or date.today()
    base = _dia(p['ultima_em']) or _dia(p['criado_em']) or hoje
    proxima = base + timedelta(days=int(p['intervalo_dias']))
    dias = (proxima - hoje).days
    situacao = 'vencida' if dias < 0 else ('vence' if dias <= DIAS_AVISO_PREVENTIVA else 'em_dia')
    return {**p, 'proxima': proxima, 'dias': dias, 'situacao': situacao}


def planos_do_equipamento(conn, codigo, hoje=None):
    return [situacao_plano(p, hoje) for p in repo.planos(conn, codigo)]


def preventivas_pendentes(conn, hoje=None):
    """Planos de equipamentos ativos que vencem em até 7 dias ou já venceram, os mais atrasados primeiro."""
    lista = [situacao_plano(p, hoje) for p in repo.planos(conn)]
    return sorted([p for p in lista if p['situacao'] != 'em_dia'], key=lambda p: p['dias'])


def criar_plano(conn, ator, codigo, form):
    eq = repo_eq.obter(conn, codigo)
    if not eq:
        raise Erro('Equipamento não encontrado.')
    descricao = ' '.join(str(form.get('descricao') or '').split())[:120]
    if len(descricao) < 3:
        raise Erro('Diga o que fazer (ex.: Limpeza e troca do rolo).')
    intervalo = str(form.get('intervalo_dias') or '').strip()
    if not intervalo.isdigit() or not 1 <= int(intervalo) <= 3650:
        raise Erro('Informe de quantos em quantos dias (ex.: 90).')
    from .equipamentos import interpretar_data
    ultima, erro = interpretar_data(form.get('ultima_em'))
    if erro:
        raise Erro('Última vez: ' + erro + '.')
    if ultima and ultima > date.today().isoformat():
        raise Erro('Última vez: está no futuro.')
    plano_id = repo.inserir_plano(conn, eq['codigo'], descricao, int(intervalo), ultima, ator.usuario)
    auditar(conn, ator, 'manutencao.criar', 'equipamento', eq['codigo'], None,
            {'plano': plano_id, 'descricao': descricao, 'intervalo_dias': int(intervalo), 'ultima_em': ultima})
    return plano_id


def registrar_feita(conn, ator, plano_id, nota=None, feita_em=None):
    """Marca a manutenção como feita hoje (ou em `feita_em`, AAAA-MM-DD): a próxima conta a partir daí."""
    p = repo.plano(conn, plano_id)
    if not p or not p['ativo']:
        raise Erro('Plano de manutenção não encontrado.')
    feita_em = feita_em or date.today().isoformat()
    nota = (nota or '').strip()[:500] or None
    repo.registrar_feita(conn, plano_id, p['codigo'], feita_em, ator.nome or ator.usuario, nota)
    auditar(conn, ator, 'manutencao.feita', 'equipamento', p['codigo'], {'ultima_em': p['ultima_em']},
            {'plano': plano_id, 'ultima_em': feita_em, 'nota': nota})
    return p


def desativar_plano(conn, ator, plano_id):
    p = repo.plano(conn, plano_id)
    if not p or not repo.desativar_plano(conn, plano_id):
        raise Erro('Plano de manutenção não encontrado.')
    auditar(conn, ator, 'manutencao.desativar', 'equipamento', p['codigo'], {'plano': plano_id, 'ativo': True},
            {'ativo': False})
    return p


# ---------------------------------------------------------------- suprimentos

def _inteiro(valor, rotulo, minimo=0, maximo=100000):
    t = str(valor if valor is not None else '').strip()
    if not re.fullmatch(r'-?\d+', t) or not minimo <= int(t) <= maximo:
        raise Erro(f'{rotulo}: informe um número inteiro de {minimo} a {maximo}.')
    return int(t)


def _nome_suprimento(form):
    nome = ' '.join(str(form.get('nome') or '').split())[:80]
    if len(nome) < 2:
        raise Erro('Informe o nome do suprimento (ex.: Toner TN-3472).')
    unidade = ' '.join(str(form.get('unidade') or 'un').split())[:12] or 'un'
    return nome, unidade


def estoque_baixo(s):
    return bool(s['ativo']) and s['estoque'] <= s['minimo']


def criar_suprimento(conn, ator, form):
    nome, unidade = _nome_suprimento(form)
    estoque = _inteiro(form.get('estoque') or 0, 'Estoque inicial')
    minimo = _inteiro(form.get('minimo') or 0, 'Estoque mínimo')
    sid = repo.inserir_suprimento(conn, nome, unidade, 0, minimo)
    if estoque:
        repo.movimentar(conn, sid, estoque, None, ator.nome or ator.usuario, 'Estoque inicial')
    auditar(conn, ator, 'suprimento.criar', 'suprimento', sid, None,
            {'nome': nome, 'unidade': unidade, 'estoque': estoque, 'minimo': minimo})
    return sid


def editar_suprimento(conn, ator, suprimento_id, form):
    s = repo.suprimento(conn, suprimento_id)
    if not s:
        raise Erro('Suprimento não encontrado.')
    nome, unidade = _nome_suprimento(form)
    minimo = _inteiro(form.get('minimo') or 0, 'Estoque mínimo')
    ativo = form.get('ativo') == '1'  # checkbox desmarcado não vem no formulário
    repo.atualizar_suprimento(conn, suprimento_id, nome, unidade, minimo, ativo)
    novo = repo.suprimento(conn, suprimento_id)
    if not estoque_baixo(novo) and novo['alertado_em']:
        repo.marcar_suprimento_alertado(conn, suprimento_id, False)
    campos = ('nome', 'unidade', 'minimo', 'ativo')
    antes = {k: s[k] for k in campos if s[k] != novo[k]}
    if antes:
        auditar(conn, ator, 'suprimento.editar', 'suprimento', suprimento_id, antes, {k: novo[k] for k in antes})
    return novo


def movimentar(conn, ator, suprimento_id, form):
    """Entrada (compra) ou saída (troca numa impressora = consumo dela). -> suprimento atualizado."""
    s = repo.suprimento(conn, suprimento_id)
    if not s:
        raise Erro('Suprimento não encontrado.')
    tipo = form.get('tipo')
    if tipo not in ('entrada', 'saida'):
        raise Erro('Escolha entrada ou saída.')
    qtd = _inteiro(form.get('quantidade') or '', 'Quantidade', 1, 10000)
    codigo = repo_eq.normalizar_codigo(form.get('equipamento')) or None
    if tipo == 'saida':
        if not s['ativo']:
            raise Erro(f'{s["nome"]} está desativado.')
        if qtd > s['estoque']:
            raise Erro(f'Só há {s["estoque"]} {s["unidade"]} de {s["nome"]} em estoque.')
        if codigo and not repo_eq.obter(conn, codigo):
            raise Erro(f'Equipamento {codigo} não encontrado.')
    else:
        codigo = None
    nota = (form.get('nota') or '').strip()[:200] or None
    quantidade = qtd if tipo == 'entrada' else -qtd
    repo.movimentar(conn, suprimento_id, quantidade, codigo, ator.nome or ator.usuario, nota)
    novo = repo.suprimento(conn, suprimento_id)
    if not estoque_baixo(novo) and novo['alertado_em']:
        repo.marcar_suprimento_alertado(conn, suprimento_id, False)  # reabasteceu: volta a avisar na próxima queda
    auditar(conn, ator, 'suprimento.movimento', 'suprimento', suprimento_id, {'estoque': s['estoque']},
            {'estoque': novo['estoque'], 'quantidade': quantidade, 'equipamento': codigo, 'nota': nota})
    return novo


def consumo(conn, dias, codigo=None):
    return repo.consumo(conn, ha(dias), codigo)


def consumo_por_impressora(conn):
    """{'90': [...], '365': [...]} para a tela de suprimentos."""
    return {dias: consumo(conn, dias) for dias in (90, 365)}


# ---------------------------------------------------------------- alerta agrupado do TI

def alertas_pendentes(conn, hoje=None):
    """Linhas NOVAS para o e-mail agrupado do TI, já marcadas para não repetir:
    - preventiva que entrou em "vence em até 7 dias" (uma vez) e, de novo, quando passa da data;
    - suprimento que chegou ao mínimo (de novo só depois de voltar acima dele)."""
    linhas = []
    for p in [situacao_plano(p, hoje) for p in repo.planos(conn)]:
        alertado = _dia(p['alertado_em'])
        if p['situacao'] == 'vence' and not alertado:
            linhas.append(f'Manutenção preventiva vence em {p["proxima"]:%d/%m/%Y}: {p["descricao"]} — '
                          f'{p["eq_nome"]} ({p["codigo"]})')
        elif p['situacao'] == 'vencida' and (not alertado or alertado <= p['proxima']):
            linhas.append(f'Manutenção preventiva ATRASADA desde {p["proxima"]:%d/%m/%Y}: {p["descricao"]} — '
                          f'{p["eq_nome"]} ({p["codigo"]})')
        else:
            continue
        repo.marcar_plano_alertado(conn, p['id'])
    for s in repo.suprimentos(conn, so_ativos=True):
        if estoque_baixo(s) and not s['alertado_em']:
            linhas.append(f'Estoque baixo: {s["nome"]} — {s["estoque"]} {s["unidade"]} (mínimo {s["minimo"]})')
            repo.marcar_suprimento_alertado(conn, s['id'], True)
    return linhas


# ---------------------------------------------------------------- ficha do equipamento

def ficha(conn, eq):
    """Tudo do inventário que a ficha do equipamento mostra."""
    codigo = eq['codigo']
    fim = fim_vida_util(eq)
    return {
        'fim_vida': fim,
        'fim_vida_passou': bool(fim) and fim < date.today(),
        'anexos': repo.anexos(conn, codigo),
        'movimentos': repo.movimentos(conn, codigo),
        'planos': planos_do_equipamento(conn, codigo),
        'registros': repo.registros(conn, codigo),
        'consumo': consumo(conn, 365, codigo),
        'suprimentos': repo.suprimentos(conn, so_ativos=True),
    }
