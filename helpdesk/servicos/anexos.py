"""Arquivos anexados aos chamados (pasta uploads/).

Regras (fase 02):
- o tipo é decidido pelo CONTEÚDO (assinatura dos primeiros bytes), nunca pela extensão ou pelo Content-Type
  que o navegador manda: só fotos (JPG, PNG, GIF, WEBP, HEIC) e vídeos (MP4/MOV, WEBM/MKV, AVI);
- limites: foto até FOTO_MAX_BYTES, vídeo até VIDEO_MAX_BYTES, MAX_POR_ENVIO por envio e MAX_POR_CHAMADO no total;
- nome no disco aleatório (IMG_/VID_ + 32 hex + extensão do tipo real); o nome original fica só no banco, para mostrar;
- quem serve o arquivo confere antes se a pessoa pode ver o chamado (rotas do TI e do portal).
"""
import io
import os
import secrets
import zipfile

from werkzeug.utils import secure_filename

from ..db.repositorios import anexos as repo

FOTO_MAX_BYTES = 15 * 1024 * 1024
VIDEO_MAX_BYTES = 60 * 1024 * 1024
MAX_POR_ENVIO = 5
MAX_POR_CHAMADO = 30

MIMETYPES = {
    'jpg': 'image/jpeg', 'png': 'image/png', 'gif': 'image/gif', 'webp': 'image/webp', 'heic': 'image/heic',
    'mp4': 'video/mp4', 'mov': 'video/quicktime', 'webm': 'video/webm', 'avi': 'video/x-msvideo',
}
_MARCAS_HEIC = (b'heic', b'heix', b'mif1', b'msf1', b'hevc')


def tipo_imagem(cabeca):
    if cabeca.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if cabeca.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if cabeca[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    if cabeca[:4] == b'RIFF' and cabeca[8:12] == b'WEBP':
        return 'webp'
    if cabeca[4:8] == b'ftyp' and cabeca[8:12] in _MARCAS_HEIC:
        return 'heic'
    return None


def tipo_video(cabeca):
    if cabeca[4:8] == b'ftyp' and cabeca[8:12] not in _MARCAS_HEIC:
        return 'mov' if cabeca[8:12] == b'qt  ' else 'mp4'
    if cabeca.startswith(b'\x1aE\xdf\xa3'):  # Matroska (WEBM/MKV)
        return 'webm'
    if cabeca[:4] == b'RIFF' and cabeca[8:12] == b'AVI ':
        return 'avi'
    return None


def mimetype(arquivo):
    return MIMETYPES.get(arquivo.rsplit('.', 1)[-1].lower(), 'application/octet-stream')


def nome_original(nome):
    """Nome para mostrar (sem caminho, sem caractere estranho, curto). Nunca é usado para abrir arquivo."""
    base = os.path.basename((nome or '').replace('\\', '/'))
    return (secure_filename(base) or 'arquivo')[:120]


def _gravar(pasta, prefixo, ext, dados):
    nome = f'{prefixo}_{secrets.token_hex(16)}.{ext}'
    with open(os.path.join(pasta, nome), 'xb') as f:  # 'x': nunca sobrescreve
        f.write(dados)
    return nome


def ler_arquivo(arq):
    """FileStorage -> (tipo 'imagem'|'video', extensão, bytes) ou erro (texto). Lê no máximo o limite + 1 byte."""
    dados = arq.read(VIDEO_MAX_BYTES + 1)
    rotulo = nome_original(arq.filename)
    ext = tipo_imagem(dados[:16])
    if ext:
        if len(dados) > FOTO_MAX_BYTES:
            return None, f'“{rotulo}” passou de {FOTO_MAX_BYTES // 2**20} MB. Tire outra foto com menos zoom.'
        return ('imagem', ext, dados), None
    ext = tipo_video(dados[:16])
    if ext:
        if len(dados) > VIDEO_MAX_BYTES:
            return None, f'O vídeo “{rotulo}” passou de {VIDEO_MAX_BYTES // 2**20} MB. Grave um trecho mais curto (até 1 minuto).'
        return ('video', ext, dados), None
    return None, f'“{rotulo}” não é foto nem vídeo (aceitos: JPG, PNG, WEBP, GIF, HEIC, MP4, MOV, WEBM, AVI).'


def salvar_lote(arquivos, pasta, ja_no_chamado=0, so_imagens=False):
    """Confere e grava vários anexos. Tudo ou nada: com qualquer erro, nada fica gravado.

    -> (lista de dicts {arquivo, tipo, nome_original, tamanho}, erros)."""
    arquivos = [a for a in (arquivos or []) if a and a.filename]
    if not arquivos:
        return [], []
    if len(arquivos) > MAX_POR_ENVIO:
        return [], [f'Envie no máximo {MAX_POR_ENVIO} arquivos de cada vez.']
    if ja_no_chamado + len(arquivos) > MAX_POR_CHAMADO:
        return [], [f'Este chamado já tem {ja_no_chamado} anexos (limite {MAX_POR_CHAMADO}).']
    lidos, erros = [], []
    for arq in arquivos:
        lido, erro = ler_arquivo(arq)
        if not erro and so_imagens and lido[0] != 'imagem':
            erro = f'“{nome_original(arq.filename)}” não é uma imagem (aqui só cabem fotos e prints).'
        if erro:
            erros.append(erro)
        else:
            lidos.append((arq.filename, *lido))
    if erros:
        return [], erros
    salvos = []
    for original, tipo, ext, dados in lidos:
        salvos.append({'arquivo': _gravar(pasta, 'IMG' if tipo == 'imagem' else 'VID', ext, dados), 'tipo': tipo,
                       'nome_original': nome_original(original), 'tamanho': len(dados)})
    return salvos, []


def separar(salvos):
    """Lista de salvar_lote -> (imagens, videos, originais) no formato de repo_chamados.inserir."""
    imagens = [s['arquivo'] for s in salvos if s['tipo'] == 'imagem']
    videos = [s['arquivo'] for s in salvos if s['tipo'] == 'video']
    return imagens, videos, {s['arquivo']: (s['nome_original'], s['tamanho']) for s in salvos}


def apagar_arquivos(pasta, salvos):
    """Desfaz a gravação quando a transação do banco falhou (o arquivo não fica órfão na pasta)."""
    for s in salvos:
        try:
            os.remove(os.path.join(pasta, s['arquivo']))
        except OSError:
            pass


def salvar_foto(arq, pasta):
    """Foto da página da etiqueta: confere o conteúdo (não só a extensão) e o tamanho. -> (nome, erro)."""
    if not arq or not arq.filename:
        return None, None
    dados = arq.read(FOTO_MAX_BYTES + 1)
    if len(dados) > FOTO_MAX_BYTES:
        return None, 'A foto passou de 15 MB. Tire outra com menos zoom ou envie sem foto.'
    ext = tipo_imagem(dados[:16])
    if not ext:
        return None, 'O arquivo enviado não é uma foto (JPG, PNG, WEBP, GIF ou HEIC).'
    return _gravar(pasta, 'IMG', ext, dados), None


def zip_do_chamado(conn, pasta, chamado_id):
    """ZIP em memória com os anexos vivos do chamado, ou None se não houver nenhum."""
    lista = repo.do_chamado(conn, chamado_id)
    if not lista:
        return None
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, 'w') as zf:
        for a in lista:
            caminho = os.path.join(pasta, os.path.basename(a['arquivo']))
            if os.path.exists(caminho):
                zf.write(caminho, os.path.basename(a['arquivo']))
    memoria.seek(0)
    return memoria
