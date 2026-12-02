"""Gera a CHAVE DE PUBLICAÇÃO do agente (uma vez só). Rodar no computador do responsável pelo TI, NUNCA no servidor.

    python agente\\scripts\\gerar_chave_publicacao.py [--privada CAMINHO]

- a privada vai para %USERPROFILE%\\AgenteTI-publicacao.key (ou --privada): guarde também uma cópia num pen
  drive/cofre. Quem tiver esse arquivo consegue mandar programa para todas as máquinas: não ponha no git, no
  servidor nem no Google Drive compartilhado;
- a pública vai para agente\\chave_publicacao.pub (essa vai no git e é embutida no executável pelo build.ps1) e
  também deve ir no .env do servidor: AGENTE_CHAVE_PUBLICACAO=<pública>.
"""
import argparse
import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(AQUI))

from agente_ti import protocolo  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--privada', default=os.path.join(os.path.expanduser('~'), 'AgenteTI-publicacao.key'))
    a = p.parse_args()
    if os.path.exists(a.privada):
        sys.exit(f'{a.privada} já existe. Não gere outra: as máquinas instaladas só aceitam a chave atual.')
    chave = protocolo.nova_privada()
    with open(a.privada, 'x', encoding='ascii') as f:
        f.write(protocolo.b64(protocolo.privada_em_bytes(chave)) + '\n')
    publica = protocolo.publica_em_b64(chave)
    with open(os.path.join(os.path.dirname(AQUI), 'chave_publicacao.pub'), 'w', encoding='ascii') as f:
        f.write(publica + '\n')
    print(f'Privada (guarde com cuidado, fora do git/servidor): {a.privada}')
    print(f'Pública: {publica}')
    print(f'Impressão digital: {protocolo.impressao_digital(publica)}')
    print('Próximos passos: commit do agente\\chave_publicacao.pub e, no .env do servidor, '
          f'AGENTE_CHAVE_PUBLICACAO={publica}')


if __name__ == '__main__':
    main()
