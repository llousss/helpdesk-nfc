# ADR 0012 — Agente das máquinas: registro, assinaturas e atualização

- **Data:** 10/11/2026 · **Situação:** aceita · **Fase:** 05

## Contexto

Menos de 40 máquinas Windows, sem AD/domínio (login pelo GCPW), notebooks que saem da rede. O HelpDesk roda em HTTP
na LAN (HTTPS interno opcional, ADR 0006). O agente precisa mandar inventário e, na fase 06, receber comandos.

## Decisão

- **Código em `agente/` no mesmo repositório** (responsável pelo TI): API e agente mudam juntos, um teste garante que o texto
  assinado é igual nos dois lados.
- **Só conexões de saída** (pull): vida a cada ~60 s (±5 s), inventário a cada N min (±10%). Nenhuma porta aberta.
- **Registro** com código do admin: único (1 uso, 24 h) ou lote (N usos, até 30 dias), revogável; no banco só o
  SHA-256. O agente gera **Ed25519** local; a privada fica em `chave.dpapi` (DPAPI do LocalSystem + ACL só SYSTEM/
  Administradores); só a pública vai ao servidor, e o pedido de registro já vem assinado por ela (prova de posse).
- **Cada pedido assinado**: `HELPDESK-AGENTE-1 \n método \n caminho \n id \n horário \n nonce \n sha256(corpo)`.
  Servidor recusa assinatura inválida, relógio fora de ±300 s e nonce repetido (tabela `agente_nonces`, 15 min).
  Ordem: assinatura → revogado (403) → relógio → nonce (pedido não autenticado não gasta nonce).
- **Cada resposta assinada** pela chave do servidor, presa ao nonce do pedido; a pública vai no instalador
  (`agente.json`) e o instalador mostra a impressão digital para conferir com a tela. Protege mesmo em HTTP; com
  HTTPS, as duas camadas somam. Chave do servidor no **banco** (o painel copia o banco na troca teste → produção) ou
  em `AGENTE_CHAVE_SERVIDOR`.
- **Atualização** com uma terceira chave, de **publicação**, que **não fica no servidor**: manifesto (produto, versão,
  SHA-256, tamanho) assinado offline (`assinar_versao.py`); servidor confere ao receber e só repassa; o agente confere
  com a pública embutida no executável. Só versão maior, sem repetir versão recusada; extração com proteção contra
  zip slip; troca atômica por junção `atual`; vigia (tarefa agendada rodando a versão antiga) volta para a anterior
  se a nova não reportar em 15 min.
- **Dados**: o servidor valida e corta tudo (tamanho de texto e de listas, tipos) e guarda o último inventário em
  JSON + colunas para filtro; histórico de mudanças em texto simples. Limites: vida 32 KB, inventário 1 MB, registro
  8 KB; frequência por dispositivo (vida 6/min, inventário 8/h) e por IP para falhas (60/min) e registro (10/h).
- **Usuário logado** desligado por padrão (LGPD, minimização); o TI liga em Administração › Agente.
- **Alertas** com um aberto por (máquina, regra), folga de 5 pontos no disco e reabertura (sem chamado novo) se
  voltar em 24 h; chamado automático opcional só para disco e SMART.

## Consequências

- Quem invadir o servidor consegue ver o inventário e (fase 06) mandar comandos permitidos, mas **não** consegue
  instalar um programa próprio nas máquinas sem a chave de publicação.
- Trocar a chave de publicação exige reinstalar o agente à mão nas máquinas.
- A janela da troca da junção (remover e recriar) é de milissegundos; se o serviço reiniciar exatamente nela, o
  WinSW tenta de novo em 10 s.
- `AGENTE_MODO=desligado` (padrão) responde 503: publicar a fase 05 não liga nada sozinho.
