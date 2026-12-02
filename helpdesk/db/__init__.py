"""Acesso ao SQLite do HelpDesk. Os repositórios (db/repositorios) recebem a conexão aberta aqui."""
import os
import sqlite3
from contextlib import contextmanager


class Banco:
    """Caminho do banco + fábrica de conexões. Uma conexão por unidade de trabalho (requisição, comando)."""

    def __init__(self, caminho):
        self.caminho = os.path.abspath(caminho)

    def conectar(self):
        conn = sqlite3.connect(self.caminho, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def conexao(self):
        """Commit no fim, rollback em erro e sempre fecha."""
        conn = self.conectar()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


def travar(conn):
    """Garante a trava de escrita (BEGIN IMMEDIATE) antes de ler-para-decidir: duas instâncias (produção e teste
    usam bancos diferentes, mas o painel e a linha de comando podem usar o mesmo) não decidem com dado velho.
    Se a conexão já escreveu nesta transação, a trava já é dela."""
    if not conn.in_transaction:
        conn.execute('BEGIN IMMEDIATE')


def placeholders(n):
    return ','.join('?' * n)
