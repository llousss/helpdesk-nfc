"""Texto assinado do protocolo agente ↔ HelpDesk. IGUAL a helpdesk/seguranca/assinatura.py (um teste compara).

Pedido:   HELPDESK-AGENTE-1 \\n MÉTODO \\n caminho \\n id do dispositivo \\n horário (unix) \\n nonce \\n sha256(corpo)
Resposta: HELPDESK-SERVIDOR-1 \\n status \\n caminho \\n nonce do pedido \\n sha256(corpo)
Pacote:   HELPDESK-PACOTE-1 \\n manifesto em JSON canônico (produto, versão, sha256, tamanho)
Comando:  HELPDESK-COMANDO-1 \\n comando em JSON canônico (fase 06: ação remota, assinada pelo servidor)
"""
import base64
import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PEDIDO = 'HELPDESK-AGENTE-1'
RESPOSTA = 'HELPDESK-SERVIDOR-1'
MANIFESTO = 'HELPDESK-PACOTE-1'
COMANDO = 'HELPDESK-COMANDO-1'


def b64(dados):
    return base64.b64encode(dados).decode('ascii')


def de_b64(texto, tamanho=None):
    try:
        dados = base64.b64decode((texto or '').strip(), validate=True)
    except (ValueError, TypeError):
        return None
    return dados if tamanho is None or len(dados) == tamanho else None


def sha256_hex(dados):
    return hashlib.sha256(dados or b'').hexdigest()


def texto_pedido(metodo, caminho, dispositivo, tempo, nonce, corpo):
    return '\n'.join((PEDIDO, metodo.upper(), caminho, dispositivo or '', str(tempo), nonce,
                      sha256_hex(corpo))).encode('utf-8')


def texto_resposta(status, caminho, nonce, corpo):
    return '\n'.join((RESPOSTA, str(int(status)), caminho, nonce or '', sha256_hex(corpo))).encode('utf-8')


def texto_manifesto(manifesto):
    return (MANIFESTO + '\n' + json.dumps(manifesto, sort_keys=True, separators=(',', ':'),
                                          ensure_ascii=True)).encode('utf-8')


def texto_comando(comando):
    """Comando de ação remota (fase 06): id (nonce), dispositivo, ação, parâmetros, simulação, emitido e validade,
    em JSON canônico. Assinado pela chave do SERVIDOR; o agente confere antes de qualquer coisa."""
    return (COMANDO + '\n' + json.dumps(comando, sort_keys=True, separators=(',', ':'),
                                        ensure_ascii=True)).encode('utf-8')


def nova_privada():
    return Ed25519PrivateKey.generate()


def privada_de_bytes(bruto):
    return Ed25519PrivateKey.from_private_bytes(bruto)


def privada_em_bytes(chave):
    return chave.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                               serialization.NoEncryption())


def publica_em_b64(chave):
    if isinstance(chave, Ed25519PrivateKey):
        chave = chave.public_key()
    return b64(chave.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def assinar(privada, texto):
    return b64(privada.sign(texto))


def confere(publica_b64, texto, assinatura_b64):
    bruto, assinatura = de_b64(publica_b64, 32), de_b64(assinatura_b64, 64)
    if bruto is None or assinatura is None:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bruto).verify(assinatura, texto)
    except InvalidSignature:
        return False
    return True


def impressao_digital(publica_b64):
    bruto = de_b64(publica_b64, 32)
    if bruto is None:
        return '—'
    h = hashlib.sha256(bruto).hexdigest().upper()
    return ' '.join(h[i:i + 4] for i in range(0, 16, 4))


def versao_tupla(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except ValueError:
        return (0,)
