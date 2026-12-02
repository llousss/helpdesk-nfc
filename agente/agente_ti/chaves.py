"""Chave privada da máquina, protegida pela DPAPI do Windows (CryptProtectData, sem pywin32).

Rodando como LocalSystem, só a conta SYSTEM da própria máquina consegue abrir o arquivo (copiar o chave.dpapi
para outro computador não adianta). A pasta ainda tem ACL só para SYSTEM e Administradores.
"""
import ctypes
import os
import sys
from ctypes import wintypes

from . import protocolo

ENTROPIA = b'agente-ti-1'
CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _Blob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _blob(dados):
    buf = ctypes.create_string_buffer(dados, len(dados))
    return _Blob(len(dados), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(dados, proteger):
    if sys.platform != 'win32':  # pragma: no cover (o agente só roda no Windows)
        raise OSError('DPAPI só existe no Windows')
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    entrada, _b1 = _blob(dados)
    entropia, _b2 = _blob(ENTROPIA)
    saida = _Blob()
    funcao = crypt32.CryptProtectData if proteger else crypt32.CryptUnprotectData
    args = (ctypes.byref(entrada), 'agente-ti' if proteger else None, ctypes.byref(entropia), None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(saida))
    if not funcao(*args):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(saida.pbData, saida.cbData)
    finally:
        kernel32.LocalFree(saida.pbData)


def proteger(dados):
    return _dpapi(dados, True)


def abrir(dados):
    return _dpapi(dados, False)


def carregar_ou_criar(caminho, proteger_fn=proteger, abrir_fn=abrir):
    """-> (privada, criada_agora). A privada nunca é gravada em claro."""
    if os.path.exists(caminho):
        with open(caminho, 'rb') as f:
            return protocolo.privada_de_bytes(abrir_fn(f.read())), False
    chave = protocolo.nova_privada()
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    temp = caminho + '.tmp'
    with open(temp, 'wb') as f:
        f.write(proteger_fn(protocolo.privada_em_bytes(chave)))
    os.replace(temp, caminho)
    return chave, True
