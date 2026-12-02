"""Assinaturas Ed25519 do protocolo do agente das máquinas (fase 05, docs/api-agente.yaml, ADR 0012).

Três chaves, três papéis:
- **chave do dispositivo** (gerada na máquina, a privada nunca sai de lá): assina cada pedido do agente;
- **chave do servidor** (no banco ou em AGENTE_CHAVE_SERVIDOR): assina cada resposta da API; a pública vai no
  instalador, e o agente recusa resposta sem assinatura válida (fase 06: comandos);
- **chave de publicação** (fica com o responsável pelo TI, FORA do servidor): assina os pacotes de atualização do agente. O
  servidor só guarda e repassa a assinatura; quem invadir o servidor não consegue mandar um agente falso para as
  máquinas, porque o agente confere o pacote com a pública embutida nele.

O texto assinado é montado aqui e, igual, em agente/agente_ti/protocolo.py (um teste compara os dois).
"""
import base64
import hashlib
import hmac
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PEDIDO = 'HELPDESK-AGENTE-1'
RESPOSTA = 'HELPDESK-SERVIDOR-1'
MANIFESTO = 'HELPDESK-PACOTE-1'
COMANDO = 'HELPDESK-COMANDO-1'
_RAW = {'encoding': serialization.Encoding.Raw, 'format': serialization.PublicFormat.Raw}


def b64(dados):
    return base64.b64encode(dados).decode('ascii')


def de_b64(texto, tamanho=None):
    """Base64 estrito; None se inválido (ou com tamanho diferente do esperado)."""
    try:
        dados = base64.b64decode((texto or '').strip(), validate=True)
    except (ValueError, TypeError):
        return None
    if tamanho is not None and len(dados) != tamanho:
        return None
    return dados


def sha256_hex(dados):
    return hashlib.sha256(dados or b'').hexdigest()


def texto_pedido(metodo, caminho, dispositivo, tempo, nonce, corpo):
    return '\n'.join((PEDIDO, metodo.upper(), caminho, dispositivo or '', str(tempo), nonce,
                      sha256_hex(corpo))).encode('utf-8')


def texto_resposta(status, caminho, nonce, corpo):
    return '\n'.join((RESPOSTA, str(int(status)), caminho, nonce or '', sha256_hex(corpo))).encode('utf-8')


def texto_manifesto(manifesto):
    """Manifesto do pacote (produto, versão, sha256, tamanho) em JSON canônico."""
    return (MANIFESTO + '\n' + json.dumps(manifesto, sort_keys=True, separators=(',', ':'),
                                          ensure_ascii=True)).encode('utf-8')


def texto_comando(comando):
    """Comando de ação remota (fase 06): id (nonce), dispositivo, ação, parâmetros, simulação, emitido e validade,
    em JSON canônico. Assinado pela chave do SERVIDOR; o agente confere antes de qualquer coisa."""
    return (COMANDO + '\n' + json.dumps(comando, sort_keys=True, separators=(',', ':'),
                                        ensure_ascii=True)).encode('utf-8')


# ---------------------------------------------------------------- chaves

def nova_privada():
    return Ed25519PrivateKey.generate()


def privada_de_b64(texto):
    bruto = de_b64(texto, 32)
    if bruto is None:
        raise ValueError('Chave privada Ed25519 inválida (esperado base64 de 32 bytes).')
    return Ed25519PrivateKey.from_private_bytes(bruto)


def privada_em_b64(chave):
    return b64(chave.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                   serialization.NoEncryption()))


def publica_em_b64(chave):
    """Pública (de uma privada ou pública) em base64 de 32 bytes."""
    if isinstance(chave, Ed25519PrivateKey):
        chave = chave.public_key()
    return b64(chave.public_bytes(**_RAW))


def publica_de_b64(texto):
    bruto = de_b64(texto, 32)
    return Ed25519PublicKey.from_public_bytes(bruto) if bruto is not None else None


def impressao_digital(publica_b64):
    """Para conferir de olho (tela do TI x saída do instalador): 4 grupos do SHA-256 da chave pública."""
    bruto = de_b64(publica_b64, 32)
    if bruto is None:
        return '—'
    h = hashlib.sha256(bruto).hexdigest().upper()
    return ' '.join(h[i:i + 4] for i in range(0, 16, 4))


# ---------------------------------------------------------------- assinar e conferir

def assinar(privada, texto):
    return b64(privada.sign(texto))


def confere(publica_b64, texto, assinatura_b64):
    """Assinatura válida? Nunca levanta exceção (chave ou assinatura malformadas = False)."""
    chave = publica_de_b64(publica_b64) if isinstance(publica_b64, str) else publica_b64
    assinatura = de_b64(assinatura_b64, 64)
    if chave is None or assinatura is None:
        return False
    try:
        chave.verify(assinatura, texto)
    except InvalidSignature:
        return False
    return True


def iguais(a, b):
    return hmac.compare_digest(str(a or '').encode(), str(b or '').encode())
