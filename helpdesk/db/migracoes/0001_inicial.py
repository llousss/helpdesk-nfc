"""0001 — esquema da V1 (o que o app.py antigo criava, user_version 2).

Em Python, e não em SQL, porque adota bancos de qualquer idade: o HelpDesk original (só a tabela chamados, como o
HelpDesk-legado, às vezes já com data_conclusao), a versão das etiquetas (user_version 1) e a V1 completa. Cria só o que
falta; nada é alterado nos chamados existentes (os antigos ficam sem equipamento).
"""

SQL_CHAMADOS = '''
    CREATE TABLE IF NOT EXISTS chamados (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nome TEXT NOT NULL,
        email TEXT NOT NULL,
        descricao TEXT NOT NULL,
        imagem_filename TEXT,
        video_filename TEXT,
        status TEXT DEFAULT 'Pendente',
        data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
'''

# Colunas acrescentadas na V1 (todas opcionais: os chamados antigos ficam com NULL).
COLUNAS_V1 = (
    ('equipamento_codigo', 'TEXT'),   # TI-0042; NULL = chamado sem equipamento
    ('problema', 'TEXT'),             # botão escolhido na página da etiqueta
    ('origem', 'TEXT'),               # 'etiqueta' | 'formulario'
    ('solucao', 'TEXT'),              # o que o TI fez (opcional, ao concluir)
    ('data_inicio', 'TIMESTAMP'),     # quando foi para Em Andamento
    ('data_conclusao', 'TIMESTAMP'),  # quando foi concluído
    ('atendido_por', 'TEXT'),         # nome de quem do TI iniciou/concluiu por último
)

SQL_TABELAS = (
    '''CREATE TABLE IF NOT EXISTS equipamentos (
        codigo TEXT PRIMARY KEY,
        tipo TEXT NOT NULL,
        nome TEXT NOT NULL,
        modelo TEXT,
        serie TEXT,
        ip TEXT,
        setor TEXT,
        local TEXT,
        responsavel TEXT,
        garantia TEXT,
        suprimento TEXT,
        observacao TEXT,
        ativo INTEGER NOT NULL DEFAULT 1,
        criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        atualizado_em TIMESTAMP
    )''',
    '''CREATE TABLE IF NOT EXISTS chamado_mais_um (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chamado_id INTEGER NOT NULL,
        nome TEXT NOT NULL,
        email TEXT,
        data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''',
    '''CREATE TABLE IF NOT EXISTS usuarios (
        login TEXT PRIMARY KEY,
        nome TEXT NOT NULL,
        hash TEXT NOT NULL,
        perfil TEXT NOT NULL,
        ativo INTEGER NOT NULL DEFAULT 1,
        versao INTEGER NOT NULL DEFAULT 1,
        criado_em TEXT NOT NULL,
        alterado_em TEXT,
        ultimo_login TEXT
    )''',
    'CREATE INDEX IF NOT EXISTS idx_chamados_equipamento ON chamados (equipamento_codigo)',
    'CREATE INDEX IF NOT EXISTS idx_mais_um_chamado ON chamado_mais_um (chamado_id)',
)


def aplicar(conn):
    conn.execute(SQL_CHAMADOS)
    existentes = {r[1] for r in conn.execute('PRAGMA table_info(chamados)')}
    for coluna, tipo in COLUNAS_V1:
        if coluna not in existentes:  # nomes e tipos fixos (acima), nunca vindos de fora
            conn.execute(f'ALTER TABLE chamados ADD COLUMN {coluna} {tipo}')
    for sql in SQL_TABELAS:
        conn.execute(sql)
