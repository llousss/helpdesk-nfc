"""Versões do agente (fase 05): o admin envia o pacote (zip do build) + a assinatura feita FORA do servidor com a
chave de publicação (agente/scripts/assinar_versao.py). O servidor confere antes de aceitar e repassa a assinatura;
o agente confere de novo com a chave pública embutida nele, e também o SHA-256 e o tamanho do pacote.

Por que a chave de publicação não fica no servidor: um atualizador sem assinatura (ou com a chave no próprio
servidor) vira execução remota de código em todas as máquinas para quem invadir o servidor (docs/seguranca.md).
"""
import hashlib
import json
import os
import secrets
import zipfile

from ..db.repositorios import agente as repo
from ..seguranca import assinatura as ass
from .agente import RE_VERSAO, ErroTela, _versao_tupla
from .auditoria import auditar

PRODUTO = 'agente-ti'
EXECUTAVEL = 'AgenteTI.exe'
LIMITE_PACOTE = 150 * 1024 * 1024
LIMITE_ASSINATURA = 16 * 1024


def pasta(upload_folder):
    return os.path.join(upload_folder, 'agente')


def caminho(upload_folder, versao_row):
    return os.path.join(pasta(upload_folder), os.path.basename(versao_row['arquivo']))


def ler_assinatura(conteudo):
    """Arquivo .assinatura.json -> (manifesto dict, assinatura b64). Levanta ErroTela."""
    try:
        dados = json.loads(conteudo.decode('utf-8'))
        manifesto, assinatura = dados['manifesto'], dados['assinatura']
        assert isinstance(manifesto, dict) and isinstance(assinatura, str)
        assert set(manifesto) == {'produto', 'versao', 'sha256', 'tamanho'}
    except (UnicodeDecodeError, ValueError, KeyError, AssertionError, TypeError):
        raise ErroTela('O arquivo de assinatura não está no formato do assinar_versao.py.') from None
    return manifesto, assinatura


def conferir_manifesto(chave_publicacao, manifesto, assinatura):
    if not chave_publicacao:
        raise ErroTela('Defina AGENTE_CHAVE_PUBLICACAO no .env do servidor antes de publicar versões '
                       '(docs/agente.md, "Chave de publicação").')
    if not ass.confere(chave_publicacao, ass.texto_manifesto(manifesto), assinatura):
        raise ErroTela('Assinatura inválida: este pacote não foi assinado com a chave de publicação. Nada foi salvo.')
    if manifesto['produto'] != PRODUTO or not RE_VERSAO.match(str(manifesto['versao'])):
        raise ErroTela('Manifesto com produto ou versão inválidos.')


def _conferir_zip(caminho_zip):
    """Zip legível, com o executável na raiz e sem caminho que escape da pasta (zip slip)."""
    try:
        with zipfile.ZipFile(caminho_zip) as z:
            nomes = z.namelist()
    except (zipfile.BadZipFile, OSError):
        raise ErroTela('O pacote não é um .zip válido.') from None
    for n in nomes:
        normal = n.replace('\\', '/')
        if normal.startswith('/') or ':' in normal or '..' in normal.split('/'):
            raise ErroTela('O pacote tem caminhos inválidos.')
    if EXECUTAVEL not in nomes:
        raise ErroTela(f'O pacote precisa ter {EXECUTAVEL} na raiz (gere com agente/build.ps1).')


def publicar(conn, ator, cfg, arquivo, assinatura_arquivo, notas=''):
    """Recebe o pacote. Só grava se a assinatura, o SHA-256 e o tamanho baterem. -> versão (texto)."""
    if arquivo is None or not arquivo.filename or assinatura_arquivo is None or not assinatura_arquivo.filename:
        raise ErroTela('Envie o pacote (.zip) e o arquivo de assinatura (.assinatura.json).')
    conteudo = assinatura_arquivo.stream.read(LIMITE_ASSINATURA + 1)
    if len(conteudo) > LIMITE_ASSINATURA:
        raise ErroTela('Arquivo de assinatura grande demais.')
    manifesto, assinatura = ler_assinatura(conteudo)
    conferir_manifesto(cfg.agente_chave_publicacao, manifesto, assinatura)
    versao = manifesto['versao']
    if repo.versao(conn, versao_txt=versao):
        raise ErroTela(f'A versão {versao} já foi enviada. Gere o pacote com um número de versão novo.')

    destino_dir = pasta(cfg.upload_folder)
    os.makedirs(destino_dir, exist_ok=True)
    temp = os.path.join(destino_dir, f'.envio-{secrets.token_hex(8)}.zip')
    h, tamanho = hashlib.sha256(), 0
    try:
        with open(temp, 'wb') as f:
            while bloco := arquivo.stream.read(1024 * 1024):
                tamanho += len(bloco)
                if tamanho > LIMITE_PACOTE:
                    raise ErroTela('Pacote maior que 150 MB.')
                h.update(bloco)
                f.write(bloco)
        if h.hexdigest() != manifesto['sha256'] or tamanho != manifesto['tamanho']:
            raise ErroTela('O pacote não é o que foi assinado (SHA-256 ou tamanho diferentes). Nada foi salvo.')
        _conferir_zip(temp)
        nome = f'agente-{versao}.zip'
        os.replace(temp, os.path.join(destino_dir, nome))
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    texto_manifesto = json.dumps(manifesto, sort_keys=True, separators=(',', ':'))
    vid = repo.inserir_versao(conn, versao, nome, manifesto['sha256'], tamanho, texto_manifesto, assinatura,
                              ' '.join((notas or '').split())[:300] or None, ator.usuario)
    auditar(conn, ator, 'agente.versao.enviar', 'agente_versao', vid, None,
            {'versao': versao, 'sha256': manifesto['sha256'], 'tamanho': tamanho})
    return versao


def definir_alvo(conn, ator, versao_id):
    """As máquinas com versão menor passam a se atualizar para esta. versao_id=None: parar de distribuir."""
    antes = repo.versao_alvo(conn)
    if versao_id is not None:
        v = repo.versao(conn, versao_id)
        if v is None or v['retirada_em']:
            raise ErroTela('Versão não encontrada ou retirada.')
        if antes and _versao_tupla(v['versao']) < _versao_tupla(antes['versao']):
            raise ErroTela('O agente não volta para versão mais antiga. Para desfazer, publique uma versão nova.')
    repo.definir_alvo(conn, versao_id)
    depois = repo.versao_alvo(conn)
    auditar(conn, ator, 'agente.versao.alvo', 'agente_versao', versao_id or (antes['id'] if antes else None),
            {'alvo': antes['versao'] if antes else None}, {'alvo': depois['versao'] if depois else None})


def retirar(conn, ator, versao_id):
    v = repo.versao(conn, versao_id)
    if v is None:
        raise ErroTela('Versão não encontrada.')
    repo.retirar_versao(conn, versao_id)
    auditar(conn, ator, 'agente.versao.retirar', 'agente_versao', versao_id, None, {'versao': v['versao']})
