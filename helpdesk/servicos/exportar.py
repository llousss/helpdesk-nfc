"""Exportação de relatórios para planilha (fase 07): CSV (Excel em português abre direto: `;` e BOM) e XLSX.

O XLSX é gerado aqui mesmo (zip + XML do Office Open XML, só texto e número, uma aba): sem dependência nova no
servidor. Proteção contra "injeção de fórmula": texto que começa com = + - @ (ou tab/CR) ganha um apóstrofo na frente,
para o Excel não executar nada vindo de um chamado.
"""
import csv
import io
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

_PERIGOSO = ('=', '+', '-', '@', '\t', '\r')
_CONTROLE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def _celula_texto(valor):
    texto = _CONTROLE.sub('', str(valor))
    return "'" + texto if texto.startswith(_PERIGOSO) else texto


def csv_bytes(colunas, linhas):
    """colunas: [(chave, título)], linhas: dicts. -> bytes UTF-8 com BOM, separador ';'."""
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    w.writerow([t for _, t in colunas])
    for ln in linhas:
        w.writerow(['' if ln.get(k) is None else (ln.get(k) if isinstance(ln.get(k), (int, float))
                                                  else _celula_texto(ln.get(k))) for k, _ in colunas])
    return ('﻿' + saida.getvalue()).encode('utf-8')


def _coluna(n):
    letras = ''
    while n >= 0:
        letras = chr(65 + n % 26) + letras
        n = n // 26 - 1
    return letras


def xlsx_bytes(colunas, linhas, aba='Relatório'):
    """Planilha .xlsx com cabeçalho em negrito e a primeira linha congelada."""
    def celula(ref, valor, estilo=0):
        if valor is None or valor == '':
            return ''
        s = f' s="{estilo}"' if estilo else ''
        if isinstance(valor, bool):
            valor = 'sim' if valor else 'não'
        if isinstance(valor, (int, float)):
            return f'<c r="{ref}"{s}><v>{valor}</v></c>'
        return f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{escape(_celula_texto(valor))}</t></is></c>'

    rows = ['<row r="1">' + ''.join(celula(f'{_coluna(i)}1', t, 1) for i, (_, t) in enumerate(colunas)) + '</row>']
    for n, ln in enumerate(linhas, start=2):
        rows.append(f'<row r="{n}">' + ''.join(celula(f'{_coluna(i)}{n}', ln.get(k))
                                               for i, (k, _) in enumerate(colunas)) + '</row>')
    larguras = ''.join(f'<col min="{i + 1}" max="{i + 1}" width="{min(60, max(10, len(t) + 4))}" customWidth="1"/>'
                       for i, (_, t) in enumerate(colunas))
    planilha = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
                'state="frozen"/></sheetView></sheetViews>'
                f'<cols>{larguras}</cols><sheetData>{"".join(rows)}</sheetData></worksheet>')
    nome_aba = escape(re.sub(r'[\\/*?:\[\]]', ' ', aba)[:31])
    arquivos = {
        '[Content_Types].xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'),
        '_rels/.rels': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/></Relationships>'),
        'xl/workbook.xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{nome_aba}" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        'xl/_rels/workbook.xml.rels': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'styles" Target="styles.xml"/></Relationships>'),
        'xl/styles.xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/>'
            '</fill></fills><borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="2"><xf fontId="0"/><xf fontId="1" applyFont="1"/></cellXfs></styleSheet>'),
        'xl/worksheets/sheet1.xml': planilha,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for nome, conteudo in arquivos.items():
            z.writestr(nome, conteudo)
    return buf.getvalue()


TIPOS = {'csv': ('text/csv; charset=utf-8', csv_bytes),
         'xlsx': ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', xlsx_bytes)}


def gerar(formato, nome_base, colunas, linhas, aba='Relatório'):
    """-> (bytes, mimetype, nome do arquivo). formato inválido: ValueError."""
    if formato not in TIPOS:
        raise ValueError('formato')
    mime, funcao = TIPOS[formato]
    dados = funcao(colunas, linhas, aba) if formato == 'xlsx' else funcao(colunas, linhas)
    return dados, mime, f'{nome_base}-{datetime.now():%Y%m%d-%H%M}.{formato}'


# ---------------------------------------------------------------- relatórios

COLUNAS_RANKING = [('codigo', 'Código'), ('nome', 'Equipamento'), ('tipo', 'Tipo'), ('setor', 'Setor'),
                   ('local', 'Local'), ('total', 'Chamados'), ('horas', 'Horas parado')]

COLUNAS_CHAMADOS = [('id', 'Nº'), ('data_hora', 'Aberto em (UTC)'), ('status', 'Situação'), ('prioridade', 'Prioridade'),
                    ('categoria', 'Categoria'), ('nome', 'Solicitante'), ('email', 'E-mail'), ('colab_setor', 'Setor'),
                    ('equipamento_codigo', 'Equipamento'), ('titulo', 'Resumo'), ('resp_nome', 'Responsável'),
                    ('origem', 'Origem'), ('data_conclusao', 'Concluído em (UTC)'), ('avaliacao', 'Avaliação')]
