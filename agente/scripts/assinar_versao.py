"""Assina um pacote do agente com a chave de publicação (no computador do responsável pelo TI, nunca no servidor).

    python agente\\scripts\\assinar_versao.py dist\\agente-1.0.1.zip [--chave CAMINHO]

Gera dist\\agente-1.0.1.zip.assinatura.json (manifesto + assinatura). Envie os dois arquivos na área do TI
(Agente > Versões). O servidor confere e repassa; cada máquina confere de novo com a pública embutida nela.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import zipfile

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(AQUI))

from agente_ti import protocolo  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument('pacote')
    p.add_argument('--chave', default=os.path.join(os.path.expanduser('~'), 'AgenteTI-publicacao.key'))
    a = p.parse_args()
    m = re.fullmatch(r'agente-(\d+\.\d+\.\d+)\.zip', os.path.basename(a.pacote))
    if not m:
        sys.exit('O pacote precisa se chamar agente-X.Y.Z.zip (é o que o build.ps1 gera).')
    versao = m.group(1)
    with zipfile.ZipFile(a.pacote) as z:
        dentro = z.read('versao.txt').decode('ascii').strip()
        if dentro != versao:
            sys.exit(f'versao.txt do pacote diz {dentro}, o nome diz {versao}.')
    with open(a.chave, encoding='ascii') as f:
        privada = protocolo.privada_de_bytes(protocolo.de_b64(f.read().strip(), 32))
    with open(os.path.join(os.path.dirname(AQUI), 'chave_publicacao.pub'), encoding='ascii') as f:
        if f.read().strip() != protocolo.publica_em_b64(privada):
            sys.exit('Esta chave privada não corresponde ao agente\\chave_publicacao.pub embutido no agente.')
    with open(a.pacote, 'rb') as f:
        dados = f.read()
    manifesto = {'produto': 'agente-ti', 'versao': versao, 'sha256': hashlib.sha256(dados).hexdigest(),
                 'tamanho': len(dados)}
    saida = a.pacote + '.assinatura.json'
    with open(saida, 'w', encoding='utf-8') as f:
        json.dump({'manifesto': manifesto, 'assinatura': protocolo.assinar(privada, protocolo.texto_manifesto(manifesto))},
                  f, indent=2)
    print(f'Assinado: {saida}\nVersão {versao}, {len(dados)} bytes, sha256 {manifesto["sha256"]}')


if __name__ == '__main__':
    main()
