"""Agente TI: mantém o inventário da máquina no HelpDesk e manda um sinal de vida a cada minuto.

Só faz conexões de SAÍDA (nenhuma porta aberta), assina cada pedido com a chave da máquina e confere a assinatura
de cada resposta do servidor. Desde a 1.1.0 (fase 06) executa ações remotas de um CATÁLOGO FECHADO (acoes.py), só
com comando assinado pelo servidor, de validade curta e id nunca repetido; nada de comando ou script livre.
"""
VERSAO = '1.1.2'
NOME_SERVICO = 'AgenteTI'
