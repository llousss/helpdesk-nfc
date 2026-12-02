"""Consultas da tela Saúde do sistema e das tarefas em segundo plano (tabela tarefas_execucao)."""

TABELAS_CONTADAS = ('chamados', 'mensagens', 'equipamentos', 'usuarios', 'colaboradores', 'auditoria', 'anexos')


def tarefas(conn):
    return [dict(r) for r in conn.execute('SELECT nome, ultima FROM tarefas_execucao ORDER BY nome')]


def ultima_tarefa(conn, nome):
    r = conn.execute('SELECT ultima FROM tarefas_execucao WHERE nome = ?', (nome,)).fetchone()
    return r[0] if r else None


def marcar_tarefa(conn, nome, quando):
    conn.execute('INSERT INTO tarefas_execucao (nome, ultima) VALUES (?, ?) '
                 'ON CONFLICT (nome) DO UPDATE SET ultima = excluded.ultima', (nome, quando))


def versao_esquema(conn):
    return conn.execute('PRAGMA user_version').fetchone()[0]


def contagens(conn):
    """Linhas das tabelas principais (as que existirem)."""
    existentes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    # nomes fixos da tupla acima (nunca vêm de fora): seguro montar o SQL
    return {t: conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in TABELAS_CONTADAS if t in existentes}
