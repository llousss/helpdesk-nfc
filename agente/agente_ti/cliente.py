"""Cliente HTTP do agente: assina cada pedido e só aceita resposta assinada pelo servidor (chave do instalador).

`transporte(metodo, url, corpo, cabecalhos) -> (status, cabecalhos, corpo)` é trocável: nos testes, o cliente fala
direto com o app Flask (test_client), sem rede.
"""
import http.client
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from . import protocolo

TIMEOUT = 30
LIMITE_RESPOSTA = 1024 * 1024


class ErroRede(Exception):
    """Sem conexão, timeout ou resposta sem assinatura válida: tentar de novo mais tarde."""


class Recusado(Exception):
    """O servidor respondeu (assinado) com erro. `codigo`: revogado, relogio, replay, codigo, desligado..."""

    def __init__(self, status, codigo, mensagem, retry_after=None):
        super().__init__(f'{status} {codigo}: {mensagem}')
        self.status, self.codigo, self.mensagem, self.retry_after = status, codigo, mensagem, retry_after


def transporte_urllib(metodo, url, corpo, cabecalhos, destino=None):
    req = urllib.request.Request(url, data=corpo if metodo == 'POST' else None, method=metodo,  # noqa: S310
                                 headers=cabecalhos)  # URL do agente.json, conferida (http/https) em config.carregar
    try:
        resp = urllib.request.urlopen(req, timeout=TIMEOUT)  # noqa: S310 (URL do agente.json: http/https)
    except urllib.error.HTTPError as e:
        resp = e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ErroRede(str(e)) from None
    with resp:
        if destino is not None and resp.status == 200:
            return resp.status, dict(resp.headers), destino(resp)
        return resp.status, dict(resp.headers), resp.read(LIMITE_RESPOSTA + 1)


def transporte_origem(origem):
    """Transporte que SAI pelo IP `origem` (fase 06: confirmar a troca de IP falando com o servidor pelo IP novo;
    se o IP novo não funciona, a conexão falha e o agente volta para a configuração anterior)."""
    def transporte(metodo, url, corpo, cabecalhos, destino=None):
        u = urllib.parse.urlsplit(url)
        classe = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
        conn = classe(u.hostname, u.port, timeout=10, source_address=(origem, 0))
        try:
            conn.request(metodo, u.path + (f'?{u.query}' if u.query else ''), body=corpo if metodo == 'POST' else None,
                         headers=cabecalhos)
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read(LIMITE_RESPOSTA + 1)
        except (OSError, http.client.HTTPException) as e:
            raise ErroRede(str(e)) from None
        finally:
            conn.close()
    return transporte


class Cliente:
    def __init__(self, servidor, chave_servidor, privada=None, dispositivo='', transporte=transporte_urllib,
                 relogio=time.time):
        self.servidor = servidor.rstrip('/')
        self.chave_servidor = chave_servidor
        self.privada = privada
        self.dispositivo = dispositivo
        self.transporte = transporte
        self.relogio = relogio

    def _cabecalhos(self, metodo, caminho, corpo, dispositivo):
        tempo, nonce = int(self.relogio()), secrets.token_urlsafe(24)
        texto = protocolo.texto_pedido(metodo, caminho, dispositivo, tempo, nonce, corpo)
        cab = {'X-Agente-Tempo': str(tempo), 'X-Agente-Nonce': nonce,
               'X-Agente-Assinatura': protocolo.assinar(self.privada, texto), 'User-Agent': 'AgenteTI'}
        if dispositivo:
            cab['X-Agente-Id'] = dispositivo
        if metodo == 'POST':
            cab['Content-Type'] = 'application/json'
            cab['Content-Length'] = str(len(corpo))
        return cab, nonce

    def pedir(self, metodo, caminho, dados=None, registro=False):
        corpo = json.dumps(dados, ensure_ascii=False, separators=(',', ':')).encode('utf-8') if dados is not None else b''
        cab, nonce = self._cabecalhos(metodo, caminho, corpo, '' if registro else self.dispositivo)
        status, resp_cab, resp = self.transporte(metodo, self.servidor + caminho, corpo, cab)
        if len(resp) > LIMITE_RESPOSTA:
            raise ErroRede('Resposta grande demais.')
        assinatura = {k.lower(): v for k, v in resp_cab.items()}.get('x-servidor-assinatura', '')
        if not protocolo.confere(self.chave_servidor, protocolo.texto_resposta(status, caminho, nonce, resp), assinatura):
            raise ErroRede(f'Resposta {status} sem assinatura válida do servidor (proxy no meio? chave errada?).')
        try:
            conteudo = json.loads(resp.decode('utf-8'))
        except ValueError:
            raise ErroRede('Resposta assinada mas não é JSON.') from None
        if status >= 400:
            retry = {k.lower(): v for k, v in resp_cab.items()}.get('retry-after')
            raise Recusado(status, conteudo.get('erro', '?'), conteudo.get('mensagem', ''),
                           int(retry) if str(retry or '').isdigit() else None)
        return conteudo

    def baixar(self, caminho, destino):
        """GET assinado de um arquivo grande. `destino(resposta)` grava o fluxo. A integridade é conferida por
        quem chama (assinatura de publicação + SHA-256), não por esta resposta."""
        cab, _ = self._cabecalhos('GET', caminho, b'', self.dispositivo)
        status, _, resultado = self.transporte('GET', self.servidor + caminho, b'', cab, destino)
        if status != 200:
            raise ErroRede(f'Download recusado ({status}).')
        return resultado
