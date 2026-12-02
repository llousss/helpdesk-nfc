"""Fixtures comuns. Cada teste ganha uma pasta temporária, um banco novo e um app novo (EMAIL_MODO=log)."""
import os
import sys

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

JPEG = b'\xff\xd8\xff\xe0' + b'0' * 200
SQL_ANTIGO = '''CREATE TABLE chamados (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, email TEXT NOT NULL,
    descricao TEXT NOT NULL, imagem_filename TEXT, video_filename TEXT, status TEXT DEFAULT 'Pendente',
    data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP)'''

AMBIENTE_TESTE = {
    'EMAIL_MODO': 'log',
    'ADMIN_USER': 'admin',
    'ADMIN_SENHA': 'senha-teste',
    'SECRET_KEY': 'chave-teste',
    'URL_ETIQUETAS': 'http://helpdesk.teste',
    'EMAIL_DOMINIOS': 'empresa.exemplo',
    'EMAIL_ADMIN': 'ti@empresa.exemplo',
    'ACOES_EXIGEM_HTTPS': '0',  # o test_client fala http; o teste da exigência liga de volta
}


@pytest.fixture
def pasta(tmp_path, monkeypatch):
    for chave, valor in AMBIENTE_TESTE.items():
        monkeypatch.setenv(chave, valor)
    monkeypatch.setenv('HELPDESK_DB', str(tmp_path / 'helpdesk.db'))
    monkeypatch.setenv('HELPDESK_UPLOADS', str(tmp_path / 'uploads'))
    monkeypatch.setenv('EMPRESA_ENV', str(tmp_path / 'nao-existe.env'))  # não lê o empresa.env da máquina
    for chave in ('WPP_MODO', 'AGENTE_MODO', 'PORTA', 'COOKIE_SEGURO', 'PROXY_CONFIAVEL', 'HTTPS_URL', 'HSTS_SEGUNDOS',
                  'HTTPS_EXCETO_ETIQUETAS', 'HELPDESK_BACKUPS'):
        monkeypatch.delenv(chave, raising=False)
    return tmp_path


@pytest.fixture
def hd(pasta):
    import apoio
    return apoio.Contexto(pasta)
