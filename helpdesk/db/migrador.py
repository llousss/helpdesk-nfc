"""Migrações numeradas do banco (db/migracoes/NNNN_nome.sql ou .py), com backup antes.

- Cada migração roda uma vez só, numa transação própria, e fica registrada na tabela `migracoes`
  (número, nome, quando). `PRAGMA user_version` acompanha o maior número aplicado.
- Antes de mexer num banco que já tem dados, copia o arquivo inteiro para `backups/` (API de backup do SQLite,
  segura mesmo com o app aberto). Banco novo (sem a tabela chamados) não gera backup.
- `.sql`: comandos separados por ';' (gatilhos com BEGIN...END são respeitados). `.py`: função `aplicar(conn)`,
  para o que SQL puro não faz de forma idempotente (ex.: adotar bancos antigos com colunas faltando).
- Nunca altera nem apaga dados antigos: só acrescenta tabelas, colunas e índices.
"""
import importlib.util
import logging
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

log = logging.getLogger(__name__)

PASTA_MIGRACOES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'migracoes')
RE_ARQUIVO = re.compile(r'^(\d{4})_([a-z0-9_]+)\.(sql|py)$')

SQL_CONTROLE = '''CREATE TABLE IF NOT EXISTS migracoes (
    numero INTEGER PRIMARY KEY,
    nome TEXT NOT NULL,
    aplicada_em TEXT NOT NULL
)'''


@dataclass(frozen=True)
class Migracao:
    numero: int
    nome: str
    caminho: str

    @property
    def rotulo(self):
        return f'{self.numero:04d}_{self.nome}'


def disponiveis(pasta=PASTA_MIGRACOES):
    lista = []
    for arq in sorted(os.listdir(pasta)):
        m = RE_ARQUIVO.match(arq)
        if m:
            lista.append(Migracao(int(m.group(1)), m.group(2), os.path.join(pasta, arq)))
    numeros = [m.numero for m in lista]
    if len(numeros) != len(set(numeros)):
        raise RuntimeError(f'Duas migrações com o mesmo número em {pasta}.')
    return lista


VERSAO_ESQUEMA = max(m.numero for m in disponiveis())


def _tabelas(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def aplicadas(conn):
    if 'migracoes' not in _tabelas(conn):
        return set()
    return {r[0] for r in conn.execute('SELECT numero FROM migracoes')}


def pendentes(conn, pasta=PASTA_MIGRACOES):
    feitas = aplicadas(conn)
    return [m for m in disponiveis(pasta) if m.numero not in feitas]


def comandos_sql(texto):
    """Separa um script em comandos completos (respeita ';' dentro de gatilhos e de textos)."""
    comandos, atual = [], ''
    for linha in texto.splitlines(keepends=True):
        if not atual and (not linha.strip() or linha.lstrip().startswith('--')):
            continue
        atual += linha
        if sqlite3.complete_statement(atual):
            comandos.append(atual.strip())
            atual = ''
    if atual.strip():
        raise ValueError(f'Comando SQL incompleto no fim do arquivo: {atual[:80]!r}')
    return comandos


def _aplicar(conn, migracao):
    if migracao.caminho.endswith('.sql'):
        with open(migracao.caminho, encoding='utf-8') as f:
            for comando in comandos_sql(f.read()):
                conn.execute(comando)
        return
    spec = importlib.util.spec_from_file_location(f'helpdesk_migracao_{migracao.numero:04d}', migracao.caminho)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    modulo.aplicar(conn)


def fazer_backup(conn, pasta_backup, motivo='antes-migracao'):
    os.makedirs(pasta_backup, exist_ok=True)
    arquivo = conn.execute('PRAGMA database_list').fetchone()[2] or 'helpdesk.db'
    base = os.path.splitext(os.path.basename(arquivo))[0]
    nome = f'{base}-{motivo}-v{VERSAO_ESQUEMA:04d}-{datetime.now():%Y%m%d-%H%M%S}'
    destino = os.path.join(pasta_backup, nome + '.db')
    n = 2
    while os.path.exists(destino):  # nunca sobrescreve um backup
        destino = os.path.join(pasta_backup, f'{nome}-{n}.db')
        n += 1
    with closing(sqlite3.connect(destino)) as dst:
        conn.backup(dst)
    with closing(sqlite3.connect(destino)) as dst:  # backup que não abre não serve: confere antes de migrar
        resultado = dst.execute('PRAGMA quick_check').fetchone()[0]
    if resultado != 'ok':
        raise RuntimeError(f'O backup {destino} saiu corrompido ({resultado}); migração cancelada.')
    return destino


def migrar(caminho, pasta_backup, pasta_migracoes=PASTA_MIGRACOES):
    """Aplica as migrações pendentes. Idempotente. Devolve (rótulos aplicados, caminho do backup ou None)."""
    with closing(sqlite3.connect(caminho, timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN IMMEDIATE')  # espera (timeout) outra instância que esteja migrando
        lista = pendentes(conn, pasta_migracoes)
        tem_dados = 'chamados' in _tabelas(conn)
        conn.commit()  # solta a trava antes do backup
        if not lista:
            return [], None

        backup = None
        if tem_dados:
            backup = fazer_backup(conn, pasta_backup)
            log.info('Backup do banco antes da migração: %s', backup)

        feitas = []
        for migracao in lista:
            conn.execute('BEGIN IMMEDIATE')
            try:
                conn.execute(SQL_CONTROLE)
                if migracao.numero in aplicadas(conn):  # outra instância aplicou enquanto fazíamos o backup
                    conn.commit()
                    continue
                _aplicar(conn, migracao)
                conn.execute('INSERT INTO migracoes (numero, nome, aplicada_em) VALUES (?, ?, ?)',
                             (migracao.numero, migracao.nome, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                conn.execute(f'PRAGMA user_version = {int(migracao.numero)}')
                conn.commit()
            except Exception:
                conn.rollback()
                log.exception('Migração %s falhou; o banco ficou como estava antes dela.', migracao.rotulo)
                raise
            feitas.append(migracao.rotulo)
        if feitas:
            log.info('Banco migrado: %s', ', '.join(feitas))
        return feitas, backup


def verificar(caminho):
    """Checagem completa (integrity_check + chaves estrangeiras). Devolve lista de problemas (vazia = ok)."""
    with closing(sqlite3.connect(caminho)) as conn:
        problemas = [r[0] for r in conn.execute('PRAGMA integrity_check') if r[0] != 'ok']
        problemas += [f'chave estrangeira: {tuple(r)}' for r in conn.execute('PRAGMA foreign_key_check')]
    return problemas
