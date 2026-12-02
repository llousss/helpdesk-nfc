"""Política de senha do TI (OWASP ASVS 2.1 / NIST 800-63B): mínimo de 12 caracteres, sem regras de composição
("tem que ter maiúscula e símbolo"), recusando senhas comuns/vazadas de uma lista LOCAL (sem internet) e senhas
óbvias para o contexto (login, nome, nome da empresa, sequências).

A lista fica em `senhas_comuns.txt` (uma por linha, minúsculas). Pode ser trocada por uma maior (ex.: as mais
comuns dos vazamentos públicos) sem mudar o código; linhas com menos de 12 caracteres são ignoradas, já que o
mínimo as barra antes.
"""
import os
import re
import unicodedata

MINIMO = 12
MAXIMO = 200
ARQUIVO = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'senhas_comuns.txt')
PALAVRAS_DA_CASA = ('transportadora', 'empresa', 'helpdesk', 'suporte', 'erp', 'senha', 'password', 'admin',
                    'administrador', 'mudar', 'trocar', 'qwerty', 'teste')
SEQUENCIAS = ('0123456789012345678901234567890', 'abcdefghijklmnopqrstuvwxyzabcdefghijklmnopqrstuvwxyz',
              'qwertyuiopasdfghjklzxcvbnm', '1qaz2wsx3edc4rfv5tgb6yhn', 'qazwsxedcrfvtgbyhnujmikolp')

_comuns = None


def _sem_acento(texto):
    return ''.join(c for c in unicodedata.normalize('NFKD', texto) if not unicodedata.combining(c))


def _normal(texto):
    return _sem_acento((texto or '').lower())


def comuns():
    global _comuns
    if _comuns is None:
        try:
            with open(ARQUIVO, encoding='utf-8') as f:
                _comuns = frozenset(_normal(linha.strip()) for linha in f
                                    if len(linha.strip()) >= MINIMO and not linha.startswith('#'))
        except OSError:
            _comuns = frozenset()
    return _comuns


def _miolo(texto):
    """Tira números, símbolos e espaços do começo/fim e repetições ('Transportadora@2026!!' -> 'transportadora')."""
    return re.sub(r'^[\W\d_]+|[\W\d_]+$', '', _normal(texto))


def problema(senha, login=None, nome=None):
    """Texto do problema da senha (para a tela) ou None se ela serve."""
    if not isinstance(senha, str) or len(senha) < MINIMO:
        return f'A senha precisa de pelo menos {MINIMO} caracteres. Dica: use uma frase (ex.: três palavras soltas).'
    if len(senha) > MAXIMO:
        return 'Senha longa demais.'
    s = _normal(senha)
    compacta = re.sub(r'[\W_]+', '', s)
    if len(set(s)) < 5:
        return 'Senha repetitiva demais (poucos caracteres diferentes). Use uma frase.'
    if s in comuns() or compacta in comuns():
        return 'Essa senha aparece nas listas de senhas vazadas/comuns. Escolha outra.'
    if any(compacta in seq for seq in SEQUENCIAS):
        return 'Sequência de teclado ou de números não serve. Use uma frase.'
    proibidas = list(PALAVRAS_DA_CASA)
    if login:
        proibidas.append(_normal(login))
    for parte in _normal(nome or '').split():
        if len(parte) >= 4:
            proibidas.append(parte)
    miolo = re.sub(r'[\W_]+', '', _miolo(senha))
    sobra = miolo
    for p in sorted(set(proibidas), key=len, reverse=True):
        if p:
            sobra = sobra.replace(re.sub(r'[\W_]+', '', p), '')
    if len(sobra) < 6:  # quase tudo é login, nome, empresa ou "senha" + números (ex.: Transportadora@2026)
        return 'A senha não pode ser baseada no seu login, nome, no nome da empresa ou do sistema.'
    return None
