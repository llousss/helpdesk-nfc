"""Consultas de equipamentos (inventário). Contagens de chamados ignoram os chamados excluídos."""
import re
from datetime import datetime

from ...datas import agora, ha
from .. import placeholders
from .chamados import SQL_ABERTOS

CAMPOS = ('tipo', 'nome', 'modelo', 'serie', 'ip', 'setor', 'local', 'responsavel', 'garantia', 'suprimento',
          'observacao')
# Fase 03 (migração 0009): dados de compra e vida útil.
CAMPOS_COMPRA = ('patrimonio', 'fornecedor', 'nota_fiscal', 'custo_centavos', 'data_compra', 'vida_util_meses')
CAMPOS = CAMPOS + CAMPOS_COMPRA


def normalizar_codigo(codigo):
    return (codigo or '').strip().upper()[:20]


def obter(conn, codigo):
    codigo = normalizar_codigo(codigo)
    if not codigo:
        return None
    return conn.execute('SELECT * FROM equipamentos WHERE codigo = ?', (codigo,)).fetchone()


def proximo_codigo(conn, prefixo='TI-', evitar=()):
    """Próximo TI-NNNN livre: maior número do banco + 1, pulando os códigos de `evitar` (ex.: os do CSV)."""
    maior = 0
    for (cod,) in conn.execute('SELECT codigo FROM equipamentos WHERE codigo LIKE ?', (prefixo + '%',)):
        m = re.fullmatch(re.escape(prefixo) + r'(\d+)', cod)
        if m:
            maior = max(maior, int(m.group(1)))
    evitar = set(evitar)
    n = maior + 1
    while f'{prefixo}{n:04d}' in evitar:
        n += 1
    return f'{prefixo}{n:04d}'


def inserir(conn, dados, codigo=None):
    codigo = normalizar_codigo(codigo) or proximo_codigo(conn)
    valores = [dados.get(c) or None for c in CAMPOS]
    conn.execute(f'INSERT INTO equipamentos (codigo, {", ".join(CAMPOS)}, ativo, criado_em) '
                 f'VALUES (?, {placeholders(len(CAMPOS))}, 1, ?)', [codigo] + valores + [agora()])
    return codigo


def atualizar(conn, codigo, dados, campos=None):
    """Atualiza os campos (todos, no formulário; só `campos`, na importação CSV)."""
    campos = [c for c in CAMPOS if campos is None or c in campos]
    if not campos:
        return 0
    sets = ', '.join(f'{c} = ?' for c in campos)  # nomes vêm de CAMPOS, não do usuário
    cur = conn.execute(f'UPDATE equipamentos SET {sets}, atualizado_em = ? WHERE codigo = ?',
                       [dados.get(c) or None for c in campos] + [agora(), normalizar_codigo(codigo)])
    return cur.rowcount


def definir_ativo(conn, codigo, ativo):
    cur = conn.execute('UPDATE equipamentos SET ativo = ?, atualizado_em = ? WHERE codigo = ?',
                       (1 if ativo else 0, agora(), normalizar_codigo(codigo)))
    return cur.rowcount


def listar(conn, busca='', tipo='', setor='', situacao='ativos'):
    """Inventário com contagem de chamados (total, abertos e últimos 6 meses)."""
    where, params = [], []
    if situacao == 'ativos':
        where.append('e.ativo = 1')
    elif situacao == 'inativos':
        where.append('e.ativo = 0')
    if tipo:
        where.append('e.tipo = ?')
        params.append(tipo)
    if setor:
        where.append('e.setor = ?')
        params.append(setor)
    if busca:
        termo = f'%{busca}%'
        campos = ('e.codigo', 'e.nome', 'e.modelo', 'e.serie', 'e.ip', 'e.setor', 'e.local', 'e.responsavel',
                  'e.patrimonio')
        where.append('(' + ' OR '.join(f'{c} LIKE ?' for c in campos) + ')')
        params += [termo] * len(campos)
    sql = f'''
        SELECT e.*,
               COUNT(c.id) AS total_chamados,
               SUM(CASE WHEN c.status IN {SQL_ABERTOS} THEN 1 ELSE 0 END) AS abertos,
               SUM(CASE WHEN c.data_hora >= ? THEN 1 ELSE 0 END) AS seis_meses
        FROM equipamentos e
        LEFT JOIN chamados c ON c.equipamento_codigo = e.codigo AND c.excluido_em IS NULL
        {('WHERE ' + ' AND '.join(where)) if where else ''}
        GROUP BY e.codigo
        ORDER BY e.ativo DESC, e.codigo
    '''
    return conn.execute(sql, [ha(180)] + params).fetchall()


def por_codigos(conn, codigos):
    """Equipamentos dos códigos pedidos, na ordem pedida (sem repetir), numa consulta por lote de 500."""
    cods = list(dict.fromkeys(normalizar_codigo(c) for c in codigos if c))
    achados = {}
    for i in range(0, len(cods), 500):
        lote = cods[i:i + 500]
        for e in conn.execute(f'SELECT * FROM equipamentos WHERE codigo IN ({placeholders(len(lote))})', lote):
            achados[e['codigo']] = e
    return [achados[c] for c in cods if c in achados]


def ativos(conn):
    return conn.execute('SELECT * FROM equipamentos WHERE ativo = 1 ORDER BY codigo').fetchall()


def setores(conn):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT setor FROM equipamentos WHERE setor IS NOT NULL AND setor <> '' ORDER BY setor")]


def resumo_inventario(conn):
    hoje = datetime.now().date().isoformat()
    r = conn.execute('''
        SELECT SUM(CASE WHEN ativo = 1 THEN 1 ELSE 0 END),
               SUM(CASE WHEN ativo = 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN ativo = 1 AND garantia IS NOT NULL AND garantia <> '' AND garantia < ? THEN 1 ELSE 0 END)
        FROM equipamentos''', (hoje,)).fetchone()
    com_aberto = conn.execute(f'''
        SELECT COUNT(DISTINCT c.equipamento_codigo) FROM chamados c
        JOIN equipamentos e ON e.codigo = c.equipamento_codigo
        WHERE e.ativo = 1 AND c.status IN {SQL_ABERTOS} AND c.excluido_em IS NULL''').fetchone()[0]
    return {'ativos': r[0] or 0, 'inativos': r[1] or 0, 'garantia_vencida': r[2] or 0, 'com_aberto': com_aberto}
