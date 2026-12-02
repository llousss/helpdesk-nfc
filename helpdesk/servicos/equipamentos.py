"""Equipamentos: tipos, problemas comuns de cada tipo, validação, cadastro/edição (auditados) e importação CSV."""
import csv
import io
import re
import unicodedata
from datetime import date, datetime

from ..db.repositorios import equipamentos as repo
from . import inventario
from .auditoria import auditar, diferenca

# icone = nome do Bootstrap Icons (static/vendor/bootstrap-icons). O último problema é sempre "Outro".
TIPOS = {
    'impressora': {'rotulo': 'Impressora', 'icone': 'printer',
                   'problemas': ['Não imprime', 'Papel atolado', 'Sem toner ou tinta', 'Impressão falhada ou manchada', 'Outro']},
    'computador': {'rotulo': 'Computador', 'icone': 'pc-display',
                   'problemas': ['Não liga', 'Lento ou travando', 'Sem internet ou rede', 'Monitor sem imagem', 'Outro']},
    'notebook': {'rotulo': 'Notebook', 'icone': 'laptop',
                 'problemas': ['Não liga', 'Lento ou travando', 'Sem internet ou Wi-Fi', 'Bateria não carrega', 'Outro']},
    'monitor': {'rotulo': 'Monitor', 'icone': 'display',
                'problemas': ['Sem imagem', 'Imagem piscando ou com listras', 'Não liga', 'Outro']},
    'telefone': {'rotulo': 'Telefone', 'icone': 'telephone',
                 'problemas': ['Sem linha', 'Não toca', 'Chiado ou ruído', 'Outro']},
    'coletor': {'rotulo': 'Coletor / leitor', 'icone': 'upc-scan',
                'problemas': ['Não liga', 'Não lê o código', 'Sem conexão', 'Bateria não carrega', 'Outro']},
    'rede': {'rotulo': 'Rede / Wi-Fi', 'icone': 'router',
             'problemas': ['Sem internet', 'Wi-Fi não aparece', 'Rede lenta', 'Outro']},
    'outro': {'rotulo': 'Outro', 'icone': 'box-seam',
              'problemas': ['Não funciona', 'Outro']},
}

RE_CODIGO = re.compile(r'^[A-Z0-9][A-Z0-9-]{0,19}$')
LIMITES = {'nome': 80, 'modelo': 120, 'serie': 60, 'ip': 60, 'setor': 60, 'local': 80, 'responsavel': 80,
           'suprimento': 120, 'observacao': 500}

COLUNAS_CSV = ['codigo', 'tipo', 'nome', 'modelo', 'serie', 'ip', 'setor', 'local', 'responsavel', 'garantia',
               'suprimento', 'observacao', 'patrimonio', 'fornecedor', 'nota_fiscal', 'custo', 'data_compra',
               'vida_util_meses']


def tipo_info(tipo):
    return TIPOS.get(tipo) or TIPOS['outro']


def problemas_do(tipo):
    return tipo_info(tipo)['problemas']


def codigo_valido(codigo):
    return bool(RE_CODIGO.match(codigo or ''))


def _sem_acento(texto):
    return ''.join(c for c in unicodedata.normalize('NFD', texto or '') if unicodedata.category(c) != 'Mn').lower().strip()


def interpretar_tipo(texto):
    """'Impressora', 'impressora', 'IMPRESSORA ' ou o rótulo -> chave de TIPOS (ou None)."""
    t = _sem_acento(texto)
    if not t:
        return None
    for chave, info in TIPOS.items():
        if t == chave or t == _sem_acento(info['rotulo']):
            return chave
    sinonimos = {'pc': 'computador', 'desktop': 'computador', 'micro': 'computador', 'laptop': 'notebook',
                 'multifuncional': 'impressora', 'etiquetadora': 'impressora', 'leitor': 'coletor',
                 'switch': 'rede', 'roteador': 'rede', 'wifi': 'rede', 'wi-fi': 'rede', 'access point': 'rede',
                 'ramal': 'telefone', 'telefone ip': 'telefone'}
    return sinonimos.get(t)


def interpretar_data(texto):
    """'31/12/2027', '2027-12-31' ou vazio -> ('2027-12-31' | None, erro | None)."""
    t = (texto or '').strip()
    if not t:
        return None, None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d/%m/%y', '%d-%m-%Y'):
        try:
            return datetime.strptime(t, fmt).date().isoformat(), None
        except ValueError:
            pass
    return None, f'data "{t[:20]}" não entendida (use dd/mm/aaaa)'


def validar(form):
    """Lê o formulário (ou linha do CSV) e devolve (dados, erros)."""
    dados = {}
    for campo, limite in LIMITES.items():
        dados[campo] = ' '.join(str(form.get(campo) or '').split())[:limite] if campo != 'observacao' \
            else str(form.get(campo) or '').strip()[:limite]
    erros = []
    tipo = interpretar_tipo(form.get('tipo'))
    if not tipo:
        erros.append('Escolha o tipo do equipamento.')
    dados['tipo'] = tipo or ''
    if not dados['nome']:
        erros.append('Informe o nome (ex.: Impressora do Faturamento).')
    if not dados['setor']:
        erros.append('Informe o setor.')
    dados['garantia'], erro_data = interpretar_data(form.get('garantia'))
    if erro_data:
        erros.append('Garantia: ' + erro_data + '.')
    extras, erros_extras = inventario.validar_extras(form, interpretar_data)
    dados.update(extras)
    return dados, erros + erros_extras


def garantia_vencida(garantia):
    try:
        return bool(garantia) and date.fromisoformat(garantia) < date.today()
    except ValueError:
        return False


# ---------------------------------------------------------------- CSV

def decodificar(conteudo):
    """Bytes do CSV -> texto. Aceita UTF-8 (com ou sem BOM) e o ANSI do Excel em português."""
    for cod in ('utf-8-sig', 'cp1252'):
        try:
            return conteudo.decode(cod)
        except UnicodeDecodeError:
            pass
    return conteudo.decode('latin-1')


def _cabecalho_normalizado(nome):
    n = _sem_acento(nome).replace('º', '').replace('°', '')
    n = re.sub(r'[^a-z0-9]+', ' ', n).strip()
    apelidos = {
        'codigo': 'codigo', 'cod': 'codigo', 'etiqueta': 'codigo', 'tipo': 'tipo', 'nome': 'nome',
        'equipamento': 'nome', 'descricao': 'nome', 'modelo': 'modelo', 'serie': 'serie', 'n serie': 'serie',
        'numero de serie': 'serie', 'no serie': 'serie', 'num serie': 'serie', 'ip': 'ip', 'endereco ip': 'ip',
        'setor': 'setor', 'local': 'local', 'localizacao': 'local', 'responsavel': 'responsavel',
        'garantia': 'garantia', 'garantia ate': 'garantia', 'fim da garantia': 'garantia',
        'suprimento': 'suprimento', 'toner': 'suprimento', 'toner suprimento': 'suprimento',
        'observacao': 'observacao', 'observacoes': 'observacao', 'obs': 'observacao',
        'patrimonio': 'patrimonio', 'n patrimonio': 'patrimonio', 'plaqueta': 'patrimonio',
        'fornecedor': 'fornecedor', 'nota fiscal': 'nota_fiscal', 'nf': 'nota_fiscal', 'nota_fiscal': 'nota_fiscal',
        'n nf': 'nota_fiscal', 'custo': 'custo', 'valor': 'custo', 'valor de compra': 'custo', 'preco': 'custo',
        'data compra': 'data_compra', 'data de compra': 'data_compra', 'compra': 'data_compra',
        'data_compra': 'data_compra', 'vida util': 'vida_util_meses', 'vida util meses': 'vida_util_meses',
        'vida_util_meses': 'vida_util_meses',
    }
    return apelidos.get(n)


def ler_csv(texto, limite_linhas=2000):
    """Texto do CSV -> (linhas: list[dict], erro_geral | None). Detecta ';' ou ','."""
    texto = texto.strip('﻿')
    if not texto.strip():
        return [], 'O arquivo está vazio.'
    primeira = texto.splitlines()[0]
    sep = ';' if primeira.count(';') >= primeira.count(',') else ','
    leitor = csv.reader(io.StringIO(texto), delimiter=sep)
    try:
        cab = next(leitor)
    except StopIteration:
        return [], 'O arquivo está vazio.'
    mapa = [_cabecalho_normalizado(c) for c in cab]
    if 'nome' not in mapa or 'tipo' not in mapa:
        return [], 'A primeira linha precisa ter os títulos das colunas, com pelo menos "tipo" e "nome". ' \
                   'Baixe o modelo para ver o formato.'
    linhas = []
    for n, valores in enumerate(leitor, start=2):
        if not any(v.strip() for v in valores):
            continue
        if len(linhas) >= limite_linhas:
            return linhas, f'Só as primeiras {limite_linhas} linhas foram lidas.'
        item = {'_linha': n}
        for chave, valor in zip(mapa, valores, strict=False):  # linha curta ou longa: o que sobra é ignorado
            if chave and not item.get(chave):
                item[chave] = valor.strip()
        linhas.append(item)
    if not linhas:
        return [], 'O arquivo só tem o cabeçalho, sem equipamentos.'
    return linhas, None


def modelo_csv():
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    w.writerow(COLUNAS_CSV)
    w.writerow(['', 'Impressora', 'Impressora do Faturamento', 'Brother HL-L6402DW', 'U64105J8N123456',
                '198.51.100.61', 'Faturamento', '2º andar', 'Ana Paula', '15/03/2027', 'Toner TN-3472', '',
                'PAT-0123', 'Kalunga', '45871', '2.399,90', '15/03/2024', '60'])
    w.writerow(['', 'Computador', 'Computador da Torre de Controle', 'Lenovo M70q i3 8GB', 'MJ0F4K2P',
                '198.51.100.121', 'Operacional', 'Torre de controle', '', '', '', 'Deixar o código vazio = gera TI-0001, TI-0002…',
                '', '', '', '', '', ''])
    return '﻿' + saida.getvalue()


def _data_br(iso):
    try:
        return date.fromisoformat(iso).strftime('%d/%m/%Y') if iso else ''
    except ValueError:
        return iso


def exportar_csv(equipamentos):
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    w.writerow(COLUNAS_CSV + ['ativo', 'chamados'])
    for e in equipamentos:
        garantia = ''
        if e['garantia']:
            try:
                garantia = date.fromisoformat(e['garantia']).strftime('%d/%m/%Y')
            except ValueError:
                garantia = e['garantia']
        valores = {**dict(e), 'custo': inventario.reais(e['custo_centavos'], simbolo=False),
                   'data_compra': _data_br(e['data_compra'])}
        linha = [e['codigo'], tipo_info(e['tipo'])['rotulo']] + [valores[c] or '' for c in COLUNAS_CSV[2:]]
        linha[COLUNAS_CSV.index('garantia')] = garantia
        # Evita que o Excel interprete um campo como fórmula (=, +, -, @).
        linha = [("'" + v) if isinstance(v, str) and v[:1] in ('=', '+', '-', '@') else v for v in linha]
        w.writerow(linha + ['sim' if e['ativo'] else 'não', e['total_chamados']])
    return '﻿' + saida.getvalue()


# ---------------------------------------------------------------- escrita (auditada)

def cadastrar(conn, ator, form):
    """Novo equipamento a partir do formulário. Devolve (código, erros)."""
    dados, erros = validar(form)
    codigo = repo.normalizar_codigo(form.get('codigo'))
    if codigo:
        if not codigo_valido(codigo):
            erros.append('Código: use só letras, números e hífen (ex.: TI-0042).')
        elif repo.obter(conn, codigo):
            erros.append(f'O código {codigo} já está em uso.')
    if erros:
        return None, erros
    codigo = repo.inserir(conn, dados, codigo or None)
    auditar(conn, ator, 'equipamento.criar', 'equipamento', codigo, None, dados)
    return codigo, []


def editar(conn, ator, eq, form):
    """Salva a edição do formulário. Devolve a lista de erros (vazia = salvo)."""
    dados, erros = validar(form)
    if erros:
        return erros
    repo.atualizar(conn, eq['codigo'], dados)
    antes, depois = diferenca({c: eq[c] for c in repo.CAMPOS}, {c: dados.get(c) or None for c in repo.CAMPOS})
    if depois:
        auditar(conn, ator, 'equipamento.editar', 'equipamento', eq['codigo'], antes, depois)
        inventario.registrar_movimentos(conn, ator, eq['codigo'], dict(eq), dados)
    return []


def definir_ativo(conn, ator, codigo, ativo):
    eq = repo.obter(conn, codigo)
    if not eq:
        return False
    repo.definir_ativo(conn, eq['codigo'], ativo)
    if bool(eq['ativo']) != bool(ativo):
        auditar(conn, ator, 'equipamento.ativar' if ativo else 'equipamento.desativar', 'equipamento', eq['codigo'],
                {'ativo': bool(eq['ativo'])}, {'ativo': bool(ativo)})
    return True


def analisar_importacao(conn, texto):
    """Prévia da importação. Os códigos automáticos já saem na prévia, pulando os códigos que o próprio arquivo usa."""
    linhas, aviso = ler_csv(texto)
    reservados = {c for c in (repo.normalizar_codigo(i.get('codigo')) for i in linhas) if codigo_valido(c)}
    vistos = set()
    resultado = []
    for item in linhas:
        dados, erros = validar(item)
        codigo = repo.normalizar_codigo(item.get('codigo'))
        acao, auto = 'novo', False
        if codigo:
            if not codigo_valido(codigo):
                erros.append('Código inválido (use letras, números e hífen).')
            elif codigo in vistos:
                erros.append(f'Código {codigo} repetido no arquivo.')
            elif repo.obter(conn, codigo):
                acao = 'atualiza'
            vistos.add(codigo)
        elif not erros:
            codigo, auto = repo.proximo_codigo(conn, evitar=reservados), True
            reservados.add(codigo)
        # Na atualização, só os campos preenchidos no arquivo mudam (coluna ausente ou vazia não apaga nada).
        campos = [c for c in repo.CAMPOS if dados.get(c)]
        resultado.append({'linha': item['_linha'], 'codigo': codigo, 'auto': auto, 'dados': dados, 'erros': erros,
                          'campos': campos, 'acao': 'erro' if erros else acao})
    return resultado, aviso


def importar(conn, ator, previa):
    """Grava a prévia confirmada. Devolve os códigos gravados (novos e atualizados)."""
    codigos, novos, atualizados = [], 0, 0
    for p in previa:
        if p['acao'] == 'novo':
            codigos.append(repo.inserir(conn, p['dados'], p['codigo']))
            novos += 1
        elif p['acao'] == 'atualiza':
            antes = repo.obter(conn, p['codigo'])
            repo.atualizar(conn, p['codigo'], p['dados'], p['campos'])
            if antes:  # coluna vazia no arquivo não muda nada (nem conta como movimentação)
                inventario.registrar_movimentos(conn, ator, p['codigo'], dict(antes),
                                                {c: p['dados'][c] for c in p['campos']})
            codigos.append(p['codigo'])
            atualizados += 1
    if codigos:
        auditar(conn, ator, 'equipamento.importar', 'equipamento', None, None,
                {'novos': novos, 'atualizados': atualizados, 'codigos': codigos,
                 'ignoradas': sum(1 for p in previa if p['acao'] == 'erro')})
    return codigos
