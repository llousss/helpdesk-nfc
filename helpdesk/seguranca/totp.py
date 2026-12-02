"""TOTP (RFC 6238, o do Google/Microsoft Authenticator): SHA-1, 6 dígitos, passo de 30 s.

Sem dependência externa (hmac da biblioteca padrão). `verificar` aceita o passo atual e um vizinho de cada lado
(relógio do celular adiantado/atrasado até 30 s) e recusa qualquer passo já usado (`ultimo_passo`), então o mesmo
código não entra duas vezes, nem um código mais antigo que o último aceito.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

PASSO_S = 30
DIGITOS = 6
JANELA = 1  # passos aceitos antes/depois do atual
EMISSOR = 'HelpDesk TI'


def novo_segredo():
    """160 bits aleatórios em base32 (sem '='), como os apps esperam."""
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii').rstrip('=')


def _chave(segredo):
    s = (segredo or '').strip().replace(' ', '').upper()
    return base64.b32decode(s + '=' * (-len(s) % 8))


def passo_atual(agora=None):
    return int((time.time() if agora is None else agora) // PASSO_S)


def codigo(segredo, passo):
    mac = hmac.new(_chave(segredo), struct.pack('>Q', passo), hashlib.sha1).digest()
    deslocamento = mac[-1] & 0x0F
    numero = struct.unpack('>I', mac[deslocamento:deslocamento + 4])[0] & 0x7FFFFFFF
    return str(numero % 10 ** DIGITOS).zfill(DIGITOS)


def normalizar(texto):
    """'123 456' / '123-456' -> '123456'; None se não for um código de 6 dígitos."""
    t = ''.join(ch for ch in (texto or '') if not ch.isspace() and ch != '-')
    return t if len(t) == DIGITOS and t.isdigit() else None


def verificar(segredo, texto, ultimo_passo=0, agora=None):
    """Passo aceito (int) ou None. Compara todos os passos da janela em tempo constante."""
    cod = normalizar(texto)
    if not segredo or cod is None:
        return None
    atual = passo_atual(agora)
    aceito = None
    for passo in range(atual - JANELA, atual + JANELA + 1):
        if hmac.compare_digest(codigo(segredo, passo), cod) and passo > (ultimo_passo or 0) and aceito is None:
            aceito = passo
    return aceito


def uri(segredo, conta, emissor=EMISSOR):
    """otpauth://... que vai no QR Code."""
    rotulo = quote(f'{emissor}:{conta}', safe=':@')
    return f'otpauth://totp/{rotulo}?' + urlencode({'secret': segredo, 'issuer': emissor, 'algorithm': 'SHA1',
                                                   'digits': DIGITOS, 'period': PASSO_S})


def qr_svg_data_uri(texto):
    """QR Code gerado localmente (segno) como data: URI de SVG (a CSP permite img data:). None sem segno."""
    try:
        import segno
    except ImportError:
        return None
    return segno.make(texto, error='m').svg_data_uri(scale=5, border=2, dark='#000', light='#fff')


def agrupado(segredo):
    """Segredo em grupos de 4 para digitar à mão no app ('ABCD EFGH ...')."""
    return ' '.join(segredo[i:i + 4] for i in range(0, len(segredo), 4))
