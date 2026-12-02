# 0007 — Portal do colaborador: identidade por e-mail, sem PWA offline por enquanto

Data: 09/11/2026 · Fase 02

## Contexto

O colaborador precisa abrir e acompanhar chamados sem senha nova e sem perguntar ao TI. Os chamados antigos (etiqueta
e formulário) só guardam nome e e-mail. O sistema roda em HTTP na LAN (ADR 0006).

## Decisões

1. **Conta = e-mail da empresa** (`colaboradores.email`), entrada por código de 6 dígitos no e-mail, no mesmo padrão
   de outro sistema interno: só o HMAC (SECRET_KEY) no banco, 10 min, 5 tentativas, 1 pedido/min, 6/h por e-mail, 30/h por
   IP. A conta nasce no primeiro código certo (nome tirado do e-mail, conferido junto com o setor).
2. **Dono do chamado = mesmo e-mail** (sem diferenciar maiúsculas). Nada é copiado: os chamados antigos aparecem na
   conta no primeiro acesso. Todo acesso do portal busca o chamado **já filtrado** pelo e-mail logado; de outra
   pessoa ou inexistente dá o mesmo 404.
3. **Quem deu +1 vê só o resumo** (título, situação, linha do tempo sem a solução); conversa e anexos são do dono.
   +1 pelo portal só em chamado que apareceria como “parecido” (mesmo equipamento, ou mesma categoria e setor nos
   últimos 2 dias), para ninguém varrer ids.
4. **Nota interna** é um tipo de mensagem (`mensagens.tipo = 'nota'`, anexos com `interno = 1`); o filtro de
   mensagens públicas fica num lugar só (`db/repositorios/mensagens.py`).
5. **Status novo “Aguardando Colaborador”** (“Precisamos de você”); resposta do colaborador volta para Em Andamento.
   “Resolvido — confirme” é Concluído sem `fechado_em`; confirmação ou N dias sem resposta fecham.
6. **Previsão provisória** por categoria (horas corridas); a fase 03 troca por SLA real sem mudar a tela.
7. **PWA:** só o manifesto e o ícone (atalho na tela inicial). Service worker — e com ele o “funciona com sinal
   fraco mostrando o último estado” — exige contexto seguro (HTTPS ou localhost). Fica para depois da decisão de
   HTTPS interno (ADR 0006 / fase 04). A página do chamado já não perde o que se digita (rascunho no navegador) e
   percebe novidades sem recarregar (consulta leve a cada 20 s).

8. **E-mail de fora da empresa (≈1% dos funcionários, decisão do responsável pelo TI em 09/11/2026):** o Entrar continua no
   padrão `nome.sobrenome` + `@empresa.exemplo`, com um link discreto “Não tenho e-mail @empresa.exemplo” que pede o
   e-mail completo. O código vai para qualquer domínio (a pessoa digitou o endereço; limites de pedido valem igual) e,
   com a conta confirmada, os avisos dos próprios chamados também. Sem conta, e-mail de fora continua sem receber
   nada. `PORTAL_EMAIL_EXTERNO=0` desliga.

## Consequências

- Quem não tem e-mail nenhum continua abrindo pela etiqueta/formulário, sem “Meus chamados”.
- Em HTTP, o código e o cookie trafegam abertos no Wi-Fi: mesmo risco já registrado na ADR 0006.
