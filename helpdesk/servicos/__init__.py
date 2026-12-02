"""Regras de negócio, sem Flask. Recebem a conexão (transação do chamador) e, nas escritas, o Ator (auditoria).

Convenção: toda ESCRITA passa por um serviço, que audita. Leituras simples podem ir direto ao repositório.
"""
