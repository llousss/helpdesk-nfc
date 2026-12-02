# ADR 0013 — Ações remotas: catálogo fechado, comando assinado e "confirme ou volta" na rede

- **Data:** 11/11/2026 · **Situação:** aceita (em produção desde 11/11/2026) · **Fase:** 06

## Contexto

O TI quer resolver problemas comuns sem ir até a máquina (spooler, DNS, reinício, troca de IP). Isso transforma o
agente (serviço LocalSystem em < 40 máquinas) numa ferramenta de administração remota: se alguém conseguir mandar
"qualquer coisa" para ele, controla todas as máquinas. O canal já existe (fase 05): pedidos do agente assinados com
a chave da máquina, respostas assinadas com a chave do servidor, só conexões de saída.

## Decisão

1. **Catálogo fechado** em código, nos dois lados (`servicos/acoes.py` e `agente_ti/acoes.py`, um teste
   confere que são iguais). Cada ação tem executor próprio com comandos fixos; parâmetros validados no servidor e de
   novo no agente (lista de chaves permitidas, tipos, faixas, IPs reescritos pelo `ipaddress`, IP só privado). Não
   existe comando livre, script nem download para executar. Precisou de algo fora do catálogo: outro projeto.
2. **Comando assinado na entrega**, não no pedido: `HELPDESK-COMANDO-1` + JSON canônico com `id` (aleatório, 128
   bits, é o nonce), `dispositivo`, `acao`, `parametros`, `simulacao`, `emitido`, `expira` (10 min; o agente recusa
   validade > 15 min). O agente confere assinatura (chave do servidor do `agente.json`), destinatário, validade (±5 min
   de folga de relógio), id nunca visto (guardado no `estado.json` até vencer), catálogo e parâmetros. O id é marcado
   como usado **antes** de executar. A ação pode esperar na fila por horas (máquina desligada) sem que nenhum comando
   assinado de longa duração exista.
3. **Permissão por risco** (`remoto.baixo_risco`/`remoto.medio_risco` para técnico, `remoto.alto_risco` só admin) +
   reautenticação (senha + TOTP há < 5 min) para rede e desinstalar + **motivo** obrigatório + chamado opcional +
   auditoria de cada passo. O servidor confere a permissão do risco em cada pedido (a rota declara só o mínimo).
4. **Chave geral** (seção `acoes` das configurações, versionada) começa **desligada**. Desligada: o servidor recusa
   pedidos, não entrega e informa `ligadas: false` em toda resposta assinada; o agente recusa qualquer comando.
   Desligar não pede reautenticação (emergência) e cancela a fila; ligar pede. Por máquina: `"acoes": false` no
   `agente.json`.
5. **HTTPS obrigatório** para pedir ação (`ACOES_EXIGEM_HTTPS=1` padrão): com HTTP a sessão do técnico/admin poderia
   ser roubada no Wi-Fi e usada para pedir ações. O HTTPS interno (ADR 0006) precisa estar implantado antes de usar
   em produção.
6. **Troca de IP: confirme ou volta.** Uma por vez no sistema todo (índice único no banco), nunca em massa. Servidor
   valida sub-rede liberada, reservados, faixa do DHCP, rede/broadcast, gateway e conflito com o inventário; o agente
   faz ping/ARP antes, guarda a configuração atual em arquivo, aplica, e só a considera boa quando o servidor responde
   a um pedido que **saiu pelo IP novo** (o servidor confere o IP de origem). Sem isso no prazo (90 s padrão), volta
   sozinho; se o processo morrer no meio, volta ao subir. Sugerir reserva no DHCP para equipamentos fixos.
7. **Simulação** (`AGENTE_MODO=simulacao`) vai no comando assinado; `"modo": "simulacao"` no `agente.json` força
   numa máquina. O agente confere tudo e só registra.
8. Mensagem e aviso de reinício pela API `WTSSendMessageW` (texto nunca vira argumento de processo). Reinício usa
   `shutdown /r /t 60` com texto fixo.
9. Diagnóstico volta como .zip (≤ 3 MB, conferido como zip) guardado em `uploads/diagnosticos/`, baixado só pelo TI
   na página da ação (permissão `remoto.medio_risco`), não como anexo público do chamado.

## Consequências

- Quem invadir o **servidor** (chave do servidor) consegue mandar ações do catálogo, mas nada fora dele: o pior caso
  é reiniciar máquinas, trocar IP/DNS dentro das validações do agente (IP, gateway e DNS só privados), em várias
  máquinas ao mesmo tempo (a regra "uma por vez" está no banco, não no agente), ou desinstalar o agente. É bem menos
  que execução de código; executar código continua exigindo a chave de **publicação**, que fica fora do servidor.
- A máquina também confere a validade ao **começar** a rodar (não só ao receber) e para se o servidor recusar o
  "executando" (ação expirada/cancelada no meio); a entrega reconfere a política e o AGENTE_MODO atuais; o reinício
  confere a chave geral a cada volta do adiamento.
- "Reiniciar" é alto risco (só admin) mas **sem** reautenticação, como pedido no prompt da fase (evita pedir senha +
  código para o reinício agendado mais comum); trocar IP e desinstalar pedem. Revisar com o responsável pelo TI.
- Latência: a máquina pede a fila a cada sinal de vida (~1 min).
- O teste da troca de IP de verdade (e da reversão) depende de VM: os testes automáticos usam executor falso.
- Reinício adiado não sobrevive a reinício do serviço do agente (a ação vira "sem resposta" depois de 24 h).
