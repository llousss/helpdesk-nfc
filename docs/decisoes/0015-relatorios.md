# ADR 0015 — Relatórios: minutos úteis com mediana e p90, divisão operacional × admin, sem biblioteca

- **Data:** 12/11/2026 · **Situação:** proposta (pronta, aguardando publicação) · **Fase:** 08

## Contexto

Até a fase 07 o único número do TI era o **Ranking** (equipamentos com mais chamados) e as planilhas da fila. A fase
08 pede relatórios para decidir: painel do dia, desempenho (1ª resposta, resolução, SLA, reabertos, avaliação), onde
dói (categorias, equipamentos, setores, horários, recorrentes, chamados evitados) e inventário/custo (tempo parado,
garantia, troca, toner), com filtros, comparação, exportação e gráficos acessíveis. A equipe é pequena (poucos
técnicos), o volume é de centenas de chamados por mês, o servidor não tem internet para CDN e o banco é SQLite.

## Decisão

1. **Tempos em minutos úteis, com mediana e percentil 90, nunca só a média.** Os tempos usam o mesmo relógio do SLA
   (horário comercial, feriados, pausa em "Aguardando colaborador"; `servicos/sla.py`), para que "4 h" no relatório
   seja o mesmo "4 h" da meta. A mediana mostra o caso típico; o p90 mostra a cauda (o chamado que ficou esquecido). A
   média, distorcida por um chamado de 3 semanas, aparece no máximo como apoio.
2. **Período pela data de abertura**, em datas locais (atalhos 7, 30, 90, 180 e 365 dias terminando hoje, ou de/até;
   padrão 30 dias; no máximo 2 anos). Um chamado pertence ao período em que foi aberto; o que ainda está aberto conta
   no período, mas fica fora das medianas de resolução (não tem tempo final). Excluídos e duplicados juntados não
   contam. Com menos de 5 chamados, mediana e p90 aparecem com aviso de "poucos chamados".
3. **Comparação com o período anterior de mesmo tamanho**, imediatamente antes (ex.: 01–15/11 × 17–31/10), com a
   diferença em número e sentido ("melhor"/"pior" conforme a métrica), sem meta mágica.
4. **Divisão operacional × administração.** Abas **Hoje**, **Onde dói**, **Desempenho** (números da equipe) e
   **Ranking de equipamentos**: `relatorio.operacional` (técnico e admin). **Inventário e custo**: `relatorio.todos`
   (admin). Dentro de Desempenho, os blocos que falam de pessoas (**carga por técnico** e **comentários das
   avaliações**) são só do admin, conferido no servidor também na exportação (tabela "restrita").
5. **Carga por técnico, não ranking.** A tabela vem em ordem alfabética, sem posição nem nota: abertos agora com a
   pessoa, resolvidos no período, tempo registrado e a mediana de resolução dos que ela resolveu (como contexto de
   carga, não como meta individual). Objetivo: distribuir trabalho, não punir.
6. **"Chamados evitados" é estimativa**, rotulada como tal: votos "isso ajudou" na Ajuda + "+1" que não viraram
   chamado novo. Não é medida exata (a pessoa pode ter aberto mesmo assim, ou nem ia abrir).
7. **Custo parado configurável por tipo e regra de troca explícita.** Configuração versionada "Custos e troca"
   (Admin › Configurações): custo por hora útil parada por tipo de equipamento (padrão R$ 0, ou seja, sem custo
   até ser definido); mínimo de chamados (padrão 3) e % do valor de compra (padrão 50%). O relatório sugere troca
   quando **(chamados no período ≥ mínimo e garantia ou vida útil vencida) ou (custo parado ≥ % do valor de
   compra)**, e cada sugestão traz a justificativa escrita, para o TI concordar ou discordar com base no número.
8. **Gráficos sem biblioteca**: SVG/CSS gerados no servidor, sempre com a **tabela equivalente** logo abaixo (leitor
   de tela e quem prefere número), paleta segura para daltonismo nos dois temas e sem depender só da cor (rótulo e
   valor escritos). Nada de CDN nem JavaScript de gráfico.
9. **Sem migração nova.** Tudo é calculado das tabelas existentes (`chamados`, `sla_pausas`, `mensagens`,
   `chamado_mais_um`, `artigo_votos`, `equipamentos`, `suprimento_movimentos`, `tempo_gasto`...). A configuração nova
   usa a tabela de configurações versionadas que já existe (migração 0011).
10. **Exportação CSV/XLSX pelo mesmo `servicos/exportar.py` da fase 07** (XLSX sem dependência, proteção contra
    injeção de fórmula), em `/admin/relatorios/<tabela>.<formato>`, com a mesma permissão da aba e **auditada**.
11. **O Ranking vira uma aba dos Relatórios** ("Ranking de equipamentos"): o item de menu Ranking deu lugar a
    **Relatórios**, e a URL `/admin/ranking` continua valendo.

## Consequências

- Os números batem com a barra de SLA da fila; quem compara com uma planilha que conta horas corridas vai achar
  diferença (esperado, explicado no manual).
- Cálculo em Python sobre o período inteiro: adequado para o volume atual (centenas de chamados/mês). Se um dia
  passar de dezenas de milhares por período, rever (cache por dia ou tabela de fatos).
- Técnico vê os números da equipe (inclusive Desempenho) e não vê comentários das avaliações, carga dos colegas nem
  custo.
- O custo parado é tão bom quanto o valor configurado; começa em zero até o responsável pelo TI definir.
- Planilha exportada sai do sistema: depois do download, o controle é de quem baixou (auditoria registra quem, qual
  tabela e quais filtros).

## Alternativas descartadas

- **Média como número principal**: um chamado esquecido distorce o mês inteiro.
- **Horas corridas**: penaliza o chamado aberto na sexta às 17h55; não bate com o SLA.
- **Período pela data de conclusão**: o mesmo mês "muda" depois de fechado e mistura chamados de meses diferentes.
- **Ranking de técnicos** (mais rápido, mais chamados): incentiva pegar só o fácil e fechar sem resolver.
- **Chart.js/ECharts por CDN ou embarcado**: CDN é proibido; embarcar 200 KB+ de JS para meia dúzia de barras não
  compensa e ainda exigiria a tabela para acessibilidade.
- **`openpyxl`**: dependência nova no servidor só para escrever uma aba simples (já resolvido na fase 07).
- **Tabela de fatos/materialização com migração**: complexidade sem necessidade no volume atual.
- **Custo fixo único para todos os equipamentos**: impressora parada e notebook parado não custam o mesmo.
