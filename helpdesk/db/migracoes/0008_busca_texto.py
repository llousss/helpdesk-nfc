"""0008 — Busca de texto completo (SQLite FTS5) em título, descrição, conversa e solução dos chamados.

Em Python porque depende do FTS5 estar compilado no SQLite do Python: se não estiver, a migração não cria nada e
a fila continua buscando com LIKE (db/repositorios/fila.py detecta). Índice com acentos ignorados
(remove_diacritics 2: "impressao" acha "impressão"). Gatilhos mantêm o índice em dia; a conversa inclui as notas
internas (só o TI busca aqui).
"""
import sqlite3

SQL = (
    """CREATE VIRTUAL TABLE busca_chamados USING fts5(
        titulo, descricao, conversa, solucao, tokenize = 'unicode61 remove_diacritics 2')""",
    """INSERT INTO busca_chamados (rowid, titulo, descricao, conversa, solucao)
        SELECT c.id, COALESCE(c.problema, ''), COALESCE(c.descricao, ''),
               COALESCE((SELECT group_concat(m.texto, char(10)) FROM mensagens m
                         WHERE m.chamado_id = c.id AND m.tipo <> 'evento'), ''),
               COALESCE(c.solucao, '')
        FROM chamados c""",
    """CREATE TRIGGER busca_chamado_novo AFTER INSERT ON chamados
    BEGIN
        INSERT INTO busca_chamados (rowid, titulo, descricao, conversa, solucao)
        VALUES (NEW.id, COALESCE(NEW.problema, ''), COALESCE(NEW.descricao, ''), '', COALESCE(NEW.solucao, ''));
    END""",
    """CREATE TRIGGER busca_chamado_mudou AFTER UPDATE OF problema, descricao, solucao ON chamados
    BEGIN
        UPDATE busca_chamados SET titulo = COALESCE(NEW.problema, ''), descricao = COALESCE(NEW.descricao, ''),
               solucao = COALESCE(NEW.solucao, '') WHERE rowid = NEW.id;
    END""",
    """CREATE TRIGGER busca_mensagem AFTER INSERT ON mensagens WHEN NEW.tipo <> 'evento'
    BEGIN
        UPDATE busca_chamados SET conversa = conversa || char(10) || NEW.texto WHERE rowid = NEW.chamado_id;
    END""",
)


def fts5_disponivel(conn):
    try:
        conn.execute('CREATE VIRTUAL TABLE temp.teste_fts5 USING fts5(x)')
        conn.execute('DROP TABLE temp.teste_fts5')
        return True
    except sqlite3.OperationalError:
        return False


def aplicar(conn):
    if not fts5_disponivel(conn):
        return  # sem FTS5: a busca da fila usa LIKE
    for comando in SQL:
        conn.execute(comando)
