"""Chave PÚBLICA de publicação dos pacotes do agente (a privada fica fora do servidor; docs/agente.md).

O build.ps1 reescreve este arquivo a partir de agente/chave_publicacao.pub antes de empacotar. Vazio = o agente
recusa toda atualização automática (seguro por padrão).
"""
PUBLICACAO = ''
