# Agente das máquinas (fases 05 e 06)

Programa leve nos computadores Windows da empresa que mantém o inventário atualizado sozinho, mostra a saúde da
máquina na ficha do equipamento (aba **Máquina**) e, desde a versão **1.1.0** (fase 06), executa **ações remotas de
um catálogo fechado** (reiniciar spooler, limpar DNS, trocar IP com volta automática...). Ver a seção
**Ações remotas (fase 06)** e, para levar o agente às outras máquinas, **Implantação em ondas** no fim deste arquivo.

**Versão atual: 1.1.2** (`agente/agente_ti/__init__.py`). Histórico: 1.0.0 → 1.0.1
(inventário que falha tenta de novo em 5 min) → 1.1.0 (ações remotas) → 1.1.1 (PowerShell lido só pelo stdout) →
1.1.2 ("Renovar IP" sem adaptador em DHCP responde "Nada a renovar").

- Código: `agente/` (pacote `agente_ti`), no mesmo repositório do HelpDesk (decisão do responsável pelo TI, 10/11/2026).
- API: `/api/agente/v1/...`, contrato em [`api-agente.yaml`](api-agente.yaml). Decisões: [ADR 0012](decisoes/0012-agente-das-maquinas.md).
- Telas: **Dispositivos** (técnico/admin), aba **Máquina** na ficha do equipamento, **Administração › Agente** (admin)
  e o aviso aos colaboradores em `/ajuda/agente-das-maquinas` (portal, Ajuda).

## Como funciona, em linguagem simples

1. O TI gera um **código de registro** (vale para 1 máquina por 24 h, ou um código **de lote** para várias).
2. Roda o instalador na máquina com esse código. O agente cria uma **chave própria** da máquina (fica protegida pelo
   Windows, só a própria máquina abre) e se apresenta ao HelpDesk.
3. A cada minuto ele manda um **sinal de vida** (uso de disco e memória, IP); a cada 4 horas (configurável), o
   **inventário completo**. Tudo assinado com a chave da máquina; o HelpDesk responde também assinado.
4. O técnico liga a máquina ao equipamento (TI-xxxx) **uma vez**. Máquina sem cadastro aparece em "Sem equipamento"
   com o botão **Cadastrar como equipamento** (já preenchido).

O agente **não abre porta nenhuma** na máquina: só ele chama o HelpDesk. Notebook fora da empresa (casa, 4G) fica
offline e manda tudo quando volta para a rede. Nada fica exposto na internet.

### Sem AD/domínio: como distribuir

As máquinas da empresa **não estão num domínio** (o "AD" é o cadastro central de computadores que as empresas usam
para mandar programas e regras para todos de uma vez, por "GPO"). Aqui o login no Windows é pelo **Google
(GCPW)**. Então a distribuição é:

- **uma por uma** (recomendado para começar): pen drive ou pasta da rede com o pacote extraído + o comando que a tela
  do admin mostra, rodado como administrador;
- **várias de uma vez**: gerar um **código de lote** (ex.: 40 máquinas, 7 dias) e usar o mesmo comando em cada
  máquina. Se no futuro o Google Workspace tiver o gerenciamento de dispositivos Windows ligado, dá para mandar o
  mesmo script por lá (avaliar com o responsável pelo TI; não muda nada no agente).

## Instalar numa máquina

Pré-requisitos no servidor (uma vez): `AGENTE_MODO=simulacao` no `.env` (inventário funciona igual; ações remotas
só são REGISTRADAS pelo agente, sem fazer nada) ou `real` (ações valem de verdade) e,
para atualizações automáticas, a chave de publicação (abaixo).

1. Área do TI › **Administração › Agente** › baixe o pacote da versão em uso (`agente-X.Y.Z.zip`) e extraia na máquina.
2. **Gerar código** (pede sua senha e o app autenticador). A tela mostra o código **uma vez** e o comando pronto.
3. Na máquina, PowerShell **como administrador**, dentro da pasta extraída:

   ```
   powershell -ExecutionPolicy Bypass -File .\instalar.ps1 -Servidor http://198.51.100.10 -ChaveServidor <chave> -Codigo ABCD-EFGH-JKLM
   ```

   O instalador mostra a **impressão digital da chave do servidor**: confira com a da tela (mesmos 4 grupos).
4. Em até 1 minuto a máquina aparece em **Dispositivos**. Abra e ligue ao equipamento.

Reinstalar (mesmo comando, sem `-Codigo`) mantém a identidade. `-Reregistrar` cria identidade nova (precisa de código).

Onde fica: `C:\Program Files\AgenteTI\` (versões, junção `atual`, serviço WinSW `AgenteTI`, conta
LocalSystem) e `C:\ProgramData\AgenteTI\` (só SYSTEM e Administradores): `agente.json`, `estado.json`,
`chave.dpapi`, `logs\agente.log`.

Na máquina, para conferir: `& 'C:\Program Files\AgenteTI\atual\AgenteTI.exe' --mostrar` (id, servidor,
impressões digitais) e `--coletar` (mostra o JSON que seria enviado, sem enviar).

## Remover

```
& 'C:\Program Files\AgenteTI\desinstalar.ps1'               # mantém a identidade (reinstalar volta igual)
& 'C:\Program Files\AgenteTI\desinstalar.ps1' -ApagarDados  # apaga chave, id e logs
```

Depois, na área do TI, **Revogar** a máquina (Dispositivos › máquina › Revogar). Máquina revogada recebe 403: o agente
para de mandar e tenta de novo só uma vez por dia (continua recusado). Para voltar, reinstalar com código novo e
`-Reregistrar`.

## Logs

- Agente: `C:\ProgramData\AgenteTI\logs\agente.log` (1 MB × 5) e os do WinSW na mesma pasta.
- Servidor: recusas de assinatura/relógio/replay saem como aviso no log do HelpDesk; registro, vínculo, revogação,
  códigos e versões vão para a **auditoria**.

Mensagens comuns: "Relógio desta máquina está errado" (acertar a hora do Windows; a janela é de 5 min), "Código de
registro recusado" (gerar outro), "Resposta sem assinatura válida do servidor" (chave errada no instalador, ou algo no
meio da rede).

## Atualização do próprio agente (a parte perigosa)

Um atualizador sem assinatura vira "rodar qualquer programa em todas as máquinas" para quem invadir o servidor. Por
isso existem **duas chaves**:

- **chave do servidor** (assina as respostas da API): fica no banco (ou em `AGENTE_CHAVE_SERVIDOR`);
- **chave de publicação** (assina os pacotes): **fica com o responsável pelo TI, fora do servidor**. A parte pública vai embutida
  no executável do agente e no `.env` do servidor (`AGENTE_CHAVE_PUBLICACAO`).

### Chave de publicação (uma vez)

No computador do responsável pelo TI (não no servidor):

```
python agente\scripts\gerar_chave_publicacao.py
```

Grava a privada em `%USERPROFILE%\AgenteTI-publicacao.key` (guarde uma cópia num pen drive/cofre; nunca no
git, no servidor ou em pasta compartilhada) e a pública em `agente\chave_publicacao.pub` (vai no git). Ponha a pública
no `.env` do servidor: `AGENTE_CHAVE_PUBLICACAO=...`. Se a privada vazar: gerar outra, publicar um agente novo com a
pública nova **instalando à mão** nas máquinas (as antigas só aceitam a chave antiga).

### Publicar uma versão

1. Aumente `VERSAO` em `agente\agente_ti\__init__.py`.
2. `powershell -ExecutionPolicy Bypass -File agente\build.ps1 -WinSW C:\caminho\WinSW-x64.exe` (o mesmo WinSW
   usado nos serviços do servidor) → `agente\dist\agente-X.Y.Z.zip`.
3. `python agente\scripts\assinar_versao.py agente\dist\agente-X.Y.Z.zip` → `...zip.assinatura.json`.
4. Área do TI › Agente › **Versões** › enviar os dois arquivos (pede reautenticação). O servidor confere assinatura,
   SHA-256 e tamanho; pacote sem assinatura válida é recusado e nada é gravado.
5. **Distribuir**. Cada máquina, na próxima vida: confere de novo a assinatura com a chave embutida, baixa, confere
   SHA-256 e tamanho, extrai em `versoes\X.Y.Z`, agenda um **vigia** (tarefa do Windows rodando a versão antiga) e
   troca a junção `atual`. O WinSW sobe a versão nova. Se ela **não falar com o servidor em 15 minutos**, o vigia
   volta a junção para a anterior, reinicia o serviço e marca a versão como recusada naquela máquina.

Regras: só versão **maior** que a instalada (sem voltar para versão velha; para desfazer, publique uma nova); versão
recusada não é tentada de novo; agente sem chave de publicação embutida nunca se atualiza.

## O que o agente coleta (texto para os colaboradores)

O mesmo texto está no portal, em **Ajuda › Agente das máquinas** (`/ajuda/agente-das-maquinas`), e linkado na aba
Máquina.

**Lê:** nome do computador, fabricante, modelo e número de série; processador, memória e discos (espaço livre e saúde
SMART); versão do Windows e últimas atualizações; se o antivírus está ligado e atualizado; rede (IP, máscara,
gateway, DNS, DHCP, Wi-Fi/cabo, MAC); há quanto tempo está ligado; impressoras instaladas e fila; programas
instalados (nome e versão); resumo dos erros graves do Windows nas últimas 24 h (fonte, código, quantidade, primeira
linha da mensagem); **usuário conectado só se o TI ligar** (Administração › Agente › Coleta; padrão desligado).

**Nunca lê:** arquivos e documentos, e-mails, conversas, histórico do navegador, telas, teclado, senhas, câmera,
microfone.

**Ações do TI (desde a 1.1.0):** o TI pode pedir à máquina só ações de uma lista fechada (ex.: reiniciar o serviço de
impressão, limpar o cache de internet, mostrar um aviso na tela, reiniciar com aviso). Ações que aparecem na tela
(aviso, reinício) mostram uma janela para quem está usando; as outras ficam registradas no histórico do chamado, em
linguagem simples ("O TI reiniciou o serviço de impressão do seu computador"). Nenhuma ação lê seus arquivos.

## Configuração (área do admin, versionada)

Administração › Agente › **Coleta e alertas**: inventário a cada N min (30–1440), usuário conectado (sim/não),
alertas (disco abaixo de N% — fecha só acima de N+5%; sem contato há mais de N dias; antivírus com definições de
mais de N dias; aviso SMART) e **chamado automático** opcional para disco e SMART (um só por alerta; se o alerta
voltar em menos de 24 h, reabre o mesmo, sem chamado novo). Histórico em Configurações › Histórico › Agente.

## Testar sem instalar (máquina de desenvolvimento)

```
powershell -ExecutionPolicy Bypass -File agente\build.ps1 -SemWinSW
agente\build\dist\AgenteTI\AgenteTI.exe --dados C:\temp\agente --uma-vez
```

Com um `C:\temp\agente\agente.json` (`servidor`, `chave_servidor`, `codigo_registro`) apontando para uma instância de
teste com `AGENTE_MODO=simulacao`. Sem administrador a chave fica protegida pela DPAPI do seu usuário. Instalar como
serviço e testar a atualização de verdade só na máquina de desenvolvimento ou numa VM.

## Ações remotas (fase 06)

Para o TI resolver problemas comuns sem ir até a máquina. **É uma ferramenta de administração remota: o desenho de
segurança vem antes da conveniência.** Decisões em [ADR 0013](decisoes/0013-acoes-remotas.md); ameaças em
[`seguranca.md`](seguranca.md).

### Regra de ouro

- **Catálogo fechado.** Só existem as ações da tabela abaixo, cada uma implementada no agente com parâmetros
  validados no servidor (`helpdesk/servicos/acoes.py`) **e de novo** no agente (`agente/agente_ti/acoes.py`).
  Não existe "rodar comando", script, PowerShell livre nem "baixar e executar". Os scripts do agente são fixos; os
  únicos valores que entram neles são MAC e IPs reescritos pelo `ipaddress` (`windows.py`). O texto da mensagem na
  tela vai pela API do Windows (`WTSSendMessageW`), nunca por linha de comando. Precisar de algo fora do catálogo é
  **outro projeto, com outra análise**.
- **Todo pedido:** permissão do risco + **motivo** obrigatório + chamado (opcional, recomendado) + **auditoria**
  (pedido, entrega, início, adiamento, resultado, cancelamento, expiração) + **comando assinado** pela chave do
  servidor, montado na hora da entrega, válido por **10 min** e com **id aleatório** que o agente nunca aceita duas
  vezes.
- **Modo simulação** (`AGENTE_MODO=simulacao`; obrigatório na instância de teste): o agente recebe, confere tudo e
  só registra o que faria ("Simulação: rodaria ipconfig /flushdns. Nada foi feito."). A produção passa para
  `AGENTE_MODO=real` só depois dos testes numa máquina do TI.

### Catálogo

| Ação | Risco | Quem pode | O que faz | O colaborador vê |
|---|---|---|---|---|
| Atualizar inventário agora | baixo | técnico | manda o inventário completo já | nada |
| Reiniciar o serviço de impressão | baixo | técnico | para o spooler, (opção) apaga a fila presa, liga de novo | histórico do chamado |
| Renovar o IP (DHCP) | baixo | técnico | `ipconfig /renew` (sem `/release`: se o DHCP não responder, fica o IP atual) | histórico do chamado |
| Limpar o cache de DNS | baixo | técnico | `ipconfig /flushdns` | histórico do chamado |
| Reaplicar as políticas | baixo | técnico | `gpupdate /force` (responde "não" a logoff/reinício) | histórico do chamado |
| Mensagem na tela | baixo | técnico | janela "Suporte TI" com até 300 caracteres de texto | a janela |
| Pacote de diagnóstico | médio | técnico | .zip com rede, rotas, erros do Windows (48 h), discos, impressoras e o log do agente; fica na página da ação (só o TI) | histórico do chamado |
| Reiniciar com aviso | alto | admin | aviso com opção de adiar (0–3 vezes, 15–240 min), depois `shutdown /r /t 60`; agendável (até 7 dias) | a janela e a contagem do Windows |
| Alterar IP / máscara / gateway / DNS ou voltar para DHCP | alto | admin + senha e código | ver "Troca de IP" | histórico do chamado |
| Desinstalar o agente | alto | admin + senha e código | roda o `desinstalar.ps1 -ApagarDados` por tarefa agendada e **revoga** o dispositivo | nada |

Permissões (`seguranca/permissoes.py`): `remoto.baixo_risco` e `remoto.medio_risco` (técnico e admin),
`remoto.alto_risco` (só admin). Reautenticação = senha + app autenticador nos últimos 5 minutos.

### Onde fica na tela

- **Ficha do equipamento › aba Máquina**, **Dispositivos › máquina** e a **lateral do chamado** (quando o chamado tem
  equipamento com agente): botões só das ações que o seu perfil pode e que a política deixa, com o risco.
- Cada ação tem uma página com explicação, campos, motivo e chamado. As de alto risco (rede, reiniciar, desinstalar)
  mostram uma **prévia** antes de enviar ("TI-0042 · Impressora Brother · Ethernet: 198.51.100.61 → 198.51.100.70/24
  (fixo)..."). Se a confirmação de identidade vencer no meio, o que foi digitado fica guardado.
- **Dispositivos › Ações remotas** (`/admin/acoes`): fila com *aguardando a máquina*, *entregue*, *executando*,
  *concluída*, *falhou*, *revertida*, *recusada*, *expirada* (ou *sem resposta*), *cancelada*. Cancelar só enquanto
  não foi entregue. A página da ação atualiza **ao vivo** (SSE) e mostra a linha do tempo e a saída resumida.
- Com chamado ligado, o resultado entra como **nota interna** e, se deu certo, a frase simples vai para o histórico
  do colaborador.
- A máquina pede a fila a cada sinal de vida (~1 min): uma ação leva até ~1 min para começar.

### Política e chave geral (Administração › Ações remotas)

- **Chave geral**: começa **desligada**. Desligada, o servidor não aceita pedidos, não entrega nada e diz às máquinas
  (em toda resposta assinada) que as ações estão desligadas: o agente **recusa qualquer comando**, mesmo assinado.
- **Emergência:** botão **Desligar tudo** (na política e na fila). Não pede reautenticação (para ser rápido), cancela
  o que está aguardando e em até ~1 min as máquinas recusam tudo. Ligar de novo pede senha + código.
- **Catálogo**: desmarque para tirar uma ação do ar (por exemplo, deixar só o spooler no começo).
- **Troca de IP**: sub-redes onde pode haver IP fixo (vazio = só voltar para DHCP), IPs reservados, faixa do DHCP
  (proibida para IP fixo) e o prazo do "confirme ou volta" (30–300 s, padrão 90).
- Tudo versionado em Configurações › Histórico › Ações remotas e na auditoria.
- **Desligar numa máquina só** (ex.: um servidor): `"acoes": false` no `C:\ProgramData\AgenteTI\agente.json` e
  reiniciar o serviço. `"modo": "simulacao"` no mesmo arquivo força simulação só naquela máquina.
- **Desligar no servidor inteiro**: `AGENTE_MODO=desligado` (o agente para de falar com o HelpDesk).
- **HTTPS**: com `ACOES_EXIGEM_HTTPS=1` (padrão) o servidor só aceita pedido de ação pelo endereço https (senão a
  sessão do técnico trafegaria em claro no Wi-Fi). Implantar o HTTPS interno antes (proxy reverso, [ADR 0006](decisoes/0006-https-interno.md)); `0` só em
  teste.

### Troca de IP (desenho obrigatório)

1. **Formulário**: adaptador (lista do último inventário, pelo MAC), modo (fixo ou DHCP), IP, máscara, gateway, DNS.
   O servidor recusa: formato inválido, fora das sub-redes liberadas, endereço de rede/broadcast, gateway fora da
   rede, IP reservado, IP dentro da faixa do DHCP (se fixo), IP já usado por outro equipamento cadastrado ou outra
   máquina com agente, configuração igual à atual. **Uma alteração de rede por vez no sistema todo** (índice no
   banco) e nunca em massa.
2. **Sugestão na tela**: para impressora e equipamento fixo, **reserva no DHCP** (pelo MAC, no roteador/servidor
   DHCP) é mais segura que IP fixo na máquina.
3. **Prévia + senha e código + motivo.**
4. **Na máquina**: confere conflito (ping e tabela ARP); se alguém responde no IP, não aplica e responde "falhou".
   Guarda a configuração atual em `rede_pendente.json`, aplica a nova e tenta falar com o HelpDesk **saindo pelo IP
   novo** a cada 5 s até o prazo. O servidor só marca **concluída** se o pedido chegar **do IP novo**. Sem isso no
   prazo, o agente **volta sozinho** e responde **revertida** com o motivo. Se o agente cair no meio, ao subir ele
   acha o `rede_pendente.json` e volta.
5. **Resultado ao vivo**: aplicado / revertido (motivo) / sem resposta (o servidor espera prazo + 5 min). Concluída
   atualiza o IP do equipamento no inventário e grava "IP alterado pelo TI" no histórico da aba Máquina.

### Testar

- Automático: `tests/test_acoes.py` (servidor + agente de verdade pelo `test_client`, executor **falso**): matriz de
  permissão por ação, reautenticação, HTTPS, chave geral, comando adulterado/repetido/vencido/de outra máquina/de
  outra chave/fora do catálogo, validações de IP, conflito, uma por vez, confirmação pelo IP novo, reversão com o
  servidor bloqueado, agente que caiu no meio, cancelamento, expiração, diagnóstico, reinício com adiamento,
  desinstalação.
- **Nunca testar em máquina real da empresa.** A troca de IP de verdade só em **VM** (Hyper-V/VirtualBox) com o
  agente 1.1.0 instalado e `AGENTE_MODO=real` numa instância de **teste** do HelpDesk:
  1. VM com uma placa que enxergue o HelpDesk de teste. Instale o agente com um código de registro da instância de
     teste (não da produção).
  2. Na política da instância de teste: chave geral ligada, sub-rede da VM, reservados, faixa do DHCP.
  3. **Confirmada**: troque o IP para um livre da sub-rede; acompanhe a página da ação até "Concluída" e confira o
     IP novo na VM (`ipconfig`) e no inventário.
  4. **Reversão**: troque para um IP que não alcance o HelpDesk (ex.: gateway errado de propósito, ou uma regra no
     firewall do servidor de teste recusando o IP novo). Em ~90 s a VM deve voltar sozinha ao IP anterior e a ação
     aparecer como **Revertida** com o motivo.
  5. **Queda no meio**: durante a espera, `sc stop AgenteTI` e `sc start AgenteTI`: ao subir, volta.
  6. Spooler, DNS, gpupdate, mensagem, reiniciar (com adiar) e diagnóstico na mesma VM.

  Na prática, os testes reais de IP foram feitos num notebook do TI (TI-0001), sem VM: IP fixo confirmado, reversão
  sozinha em 90 s com bloqueio temporário no firewall do servidor e volta para DHCP.

## Implantação em ondas

Levar o agente às máquinas da empresa (< 40, sem AD) aos poucos: **TI → um setor piloto → empresa toda**. Cada onda só
começa quando a anterior cumpriu os critérios.

### Antes da primeira onda

1. Publicar a versão em uso (hoje a **1.1.2**) em Admin › Agente › Versões e **Distribuir**; conferir que o TI-0001
   atualizou sozinho (testa a atualização e a volta automática de verdade).
2. Rever a **política** (Administração › Ações remotas): desligar o que não for usado nas primeiras ondas (sugestão:
   deixar só inventário, spooler, DNS, DHCP, gpupdate e mensagem) e cadastrar a **faixa do DHCP** antes de qualquer troca de IP.
3. Avisar os colaboradores da onda (texto em Ajuda › **Agente das máquinas**, `/ajuda/agente-das-maquinas`: o que lê
   e o que nunca lê). Coleta do usuário conectado continua desligada (Admin › Agente › Coleta).

### As ondas

| Onda | Máquinas | Como instalar | Tempo sugerido |
|---|---|---|---|
| 0 | notebook do TI (TI-0001) | código único | — |
| 1 — TI | as outras máquinas do TI | código **único** por máquina (vale 24 h; até 72 h) | 1 semana |
| 2 — setor piloto | 5 a 8 máquinas de um setor com impressora compartilhada e gente disposta a avisar (setor **a decidir** com o responsável pelo TI) | código **de lote** (ex.: 8 máquinas, 7 dias; o lote aceita até 500 máquinas e 30 dias) | 2 semanas |
| 3 — empresa toda | o restante, em lotes de ~10 máquinas por dia, setor por setor | um código de lote por dia ou por setor (rótulo com o nome do setor) | 2 a 3 semanas |

Instalação em cada máquina: [Instalar numa máquina](#instalar-numa-máquina) (pacote + `instalar.ps1` como
administrador). Ao terminar uma onda, **revogue** o código de lote que sobrou (Admin › Agente › Códigos).

### Critérios para avançar

- Todas as máquinas da onda **online** (verde) nos últimos 5 dias úteis em que estavam ligadas; nenhuma em "sem
  contato" sem explicação (notebook que foi para casa é explicação).
- **Inventário completo** conferido em pelo menos 3 máquinas (série, RAM, discos, Windows, impressoras) e ligado ao
  equipamento certo (nenhuma em "sem equipamento").
- Nenhuma reclamação de lentidão; o serviço `AgenteTI` discreto no Gerenciador de Tarefas.
- `agente.log` das máquinas sem erro repetido (relógio errado, assinatura recusada).
- Alertas (disco, antivírus, SMART) que apareceram fazem sentido e foram tratados ou ajustados em Admin › Agente ›
  Coleta e alertas (sem enxurrada).
- Na onda 2: pelo menos uma ação de baixo risco usada num chamado real com resultado "concluída".
- Antes da onda 3: decidir quais ações de alto risco ficam ligadas (reiniciar, IP, desinstalar).

### O que acompanhar no painel de Dispositivos

- **Números no topo** e o filtro **Mostrar**: online, sem contato, com alerta, disco quase cheio, antivírus, sem
  equipamento, revogados.
- Ficha de cada máquina: último sinal de vida, versão do agente, histórico de mudanças, alertas.
- Admin › Agente › **Versões**: quantas máquinas em cada versão (todas devem chegar à versão distribuída em 1 dia útil;
  uma que voltou sozinha para a anterior indica problema na versão nova naquela máquina).
- **Dispositivos › Ações remotas**: falhou/recusada/expirada fora do comum.

### Voltar atrás

- **Uma máquina**: na máquina, `& 'C:\Program Files\AgenteTI\desinstalar.ps1'` (mantém a identidade) ou com
  `-ApagarDados`; no HelpDesk, **Revogar** a máquina (Dispositivos › máquina). Ou, de longe, a ação **Desinstalar o
  agente** (administrador, senha + código), que também revoga.
- **A onda inteira**: revogar o código de lote; desinstalar máquina por máquina como acima.
- **Uma versão ruim**: Admin › Agente › Versões › **Parar** a distribuição (as máquinas ficam onde estão; a volta
  automática em 15 min já cuida de quem não conseguiu falar com o servidor). Para corrigir, publique uma versão maior.
- **Ações remotas**: **Desligar tudo** em Administração › Ações remotas.
- **Tudo**: `AGENTE_MODO=desligado` no `.env` + reiniciar (a API responde 503 e as máquinas ficam quietas).
