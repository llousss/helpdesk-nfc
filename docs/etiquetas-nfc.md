# Etiquetas NFC / QR nos equipamentos de TI

Como cadastrar, imprimir, colar e gravar as etiquetas.

**Tudo já funciona só com o QR Code.** A tag NFC é um atalho a mais: guarda exatamente o mesmo link do
QR e abre a mesma página. Dá para etiquetar agora com QR e grudar a tag NFC depois, sem reimprimir nada.

## 0. Antes de imprimir a primeira etiqueta: decidir o endereço

O link impresso no QR é `<URL_ETIQUETAS>/e/<código>` (padrão `http://198.51.100.10/e/TI-0042`).
**Depois de colado, ele não muda.** Se o servidor trocar de IP, todas as etiquetas param de abrir.

- Se o DNS interno resolver um nome para o servidor (ex.: `suporte.empresa.exemplo`) **também nos celulares
  conectados ao Wi-Fi da empresa**, prefira o nome: `URL_ETIQUETAS=http://suporte.empresa.exemplo`.
  Teste antes: abra `http://<nome>/e/TI-0001` num celular no Wi-Fi.
- Senão, mantenha o IP fixo `http://198.51.100.10` e garanta que o servidor continue com ele (reserva no
  DHCP ou IP fixo).
- O link é curto de propósito (cabe numa NTAG213, 144 bytes, com folga) e o código é sempre maiúsculo.
- Com o HTTPS interno no ar, a página da etiqueta **continua em http** (`HTTPS_EXCETO_ETIQUETAS=1`):
  as etiquetas já impressas e os celulares sem o certificado da empresa seguem funcionando
  ([ADR 0006](decisoes/0006-https-interno.md)). Trocar `URL_ETIQUETAS` para `https://` só reimprimindo tudo.

O celular precisa estar no **Wi-Fi da empresa**: o HelpDesk só existe na rede local; no 4G a página não abre.

## 1. Cadastrar os equipamentos

**Um por um:** Área do TI › **Equipamentos** › **Cadastrar equipamento**. Só tipo, nome e setor são
obrigatórios. O código sai sozinho (TI-0001, TI-0002…) ou pode ser digitado (para reaproveitar etiquetas
já impressas). Depois de salvar, a ficha abre com o botão **Imprimir etiqueta**.

**Em lote (etiquetagem inicial):** **Equipamentos › Importar planilha**.
1. Baixe o modelo (`modelo-equipamentos.csv`) e abra no Excel.
2. Uma linha por equipamento: `codigo; tipo; nome; modelo; serie; ip; setor; local; responsavel; garantia; suprimento; observacao`.
   - `codigo` vazio = automático. Código que já existe = os dados dele são **atualizados**.
   - `tipo`: Impressora, Computador, Notebook, Monitor, Telefone, Coletor / leitor, Rede / Wi-Fi, Outro
     (aceita também pc, desktop, laptop, multifuncional, switch, roteador…).
   - `garantia` em dd/mm/aaaa.
3. *Arquivo › Salvar como › CSV (separado por ponto e vírgula)* e envie. A tela mostra o que vai ser
   criado/atualizado e as linhas com erro **antes** de gravar.
4. Depois de importar, o aviso **Imprimir etiquetas** imprime só os importados.

Sugestão para a 1ª leva: impressoras e computadores de uso compartilhado.

**Exportar CSV** (na lista de equipamentos) baixa o inventário inteiro para conferência/backup.

## 2. Imprimir

- Na ficha: **Imprimir etiqueta** (grande) ou **Pequena**.
- Em lote: marque os equipamentos na lista (ou **Marcar todos**), escolha o tamanho no rodapé da tabela e
  clique **Imprimir etiquetas**.
  - **Grande:** 2 por linha, ~8,8 cm × 5 cm, QR e círculo da tag de 2,8 cm (cabe tag redonda de 25 mm).
    Impressora, gabinete, rack.
  - **Pequena:** 3 por linha, ~6 cm × 3,7 cm, QR e círculo da tag de 2 cm. Monitor, telefone, coletor.
- A etiqueta mostra o código na faixa preta e as duas formas de abrir o chamado: **Aproxime** (círculo
  "NFC", onde vai a tag) **ou** **Câmera** (QR). Só preto e cinza: imprime igual em impressora P&B. Se a
  faixa sair branca, ligue **Gráficos de plano de fundo** na janela de impressão.
- Na janela de impressão do navegador: **escala 100%** (não “ajustar à página”), margens padrão.
  Papel adesivo A4 comum serve; recorte na linha pontilhada. Se for colar onde há atrito/limpeza, uma
  fita transparente por cima protege a impressão.
- Teste uma etiqueta impressa com a câmera do celular antes de imprimir o lote.

## 3. Onde colar

- **Impressora:** perto do painel/visor, onde a pessoa olha quando dá problema.
- **Gabinete e monitor:** são de metal, e **em metal a tag NFC comum não lê**. Cole na moldura plástica
  (frente do monitor, painel frontal do gabinete) ou use **tag anti-metal**. O QR funciona em qualquer lugar.
- **Coletor / telefone:** etiqueta pequena na parte de trás, sem cobrir saída de ar ou bateria.
- Nunca em cima de número de série, selo de garantia ou saída de ventilação.

## 4. Gravar as tags NFC (quando chegarem)

Tags recomendadas: **NTAG213** (144 bytes) ou **NTAG215**, adesivas; **anti-metal** para metal.

Com o app gratuito **NFC Tools** (Android ou iPhone):

1. Abra a ficha do equipamento e toque em **Copiar link** (ou leia o QR da etiqueta e copie o link).
   O link é o que aparece na ficha, por exemplo `http://198.51.100.10/e/TI-0042`.
2. NFC Tools › **Escrever** › **Adicionar um registro** › **URL / URI** › cole o link **inteiro**
   (com `http://`). Grave **só esse registro**: nada de texto, contato ou outros dados.
3. **Escrever** › encoste a tag no celular.
4. **Teste**: com a tela do celular desbloqueada, encoste na tag; tem de abrir a página do equipamento
   certo. Confira o nome e o código na página.
5. **Travar a tag** (NFC Tools › Outros › **Bloquear a tag**). É **permanente**: depois disso ninguém
   regrava (nem o TI). Trave só depois do teste do item 4.
6. Cole a tag **no círculo "NFC" da etiqueta**: por cima (tag branca) ou por baixo do papel adesivo, centrada
   no círculo. É ali que o colaborador vai encostar o celular.

Dicas:
- No Android, o NFC precisa estar ligado (Configurações › Conexões › NFC). No iPhone (XS em diante) a
  leitura de tags com URL funciona com a tela desbloqueada, sem app.
- Se o celular não reagir, a tag pode estar em metal ou o ponto de leitura do celular é outro (geralmente
  no meio das costas; em alguns, perto da câmera).
- Vale gravar várias tags em sequência: o NFC Tools tem a opção de repetir a última gravação.

## 5. Avisar a equipe e acompanhar

- **Cartaz A4 para os setores**: Área do TI › **Etiquetas** › **Cartaz para os setores** (`/admin/cartaz`).
  Explica como abrir chamado pelo QR, pelo celular ou pelo PC e o que esperar (prazo de 1ª resposta e horário de
  atendimento das Configurações). Dá para pôr o nome do setor e o contato do TI e escolher o tamanho do QR. O QR do
  cartaz leva ao portal (`URL_ETIQUETAS`), não a um equipamento. Colar perto das impressoras compartilhadas e na
  entrada de cada setor.
- No primeiro mês, acompanhar em **Relatórios › Onde dói** os equipamentos com mais chamados e os **chamados
  evitados pelo +1**, e a aba **Ranking de equipamentos**.

## Como funciona para quem abre o chamado

1. Lê o QR / encosta o celular → abre `…/e/TI-0042` com o nome e o local do equipamento.
2. Se já existe chamado aberto para ele: aviso amarelo com **Também estou com esse problema** (+1), em
   vez de abrir outro. Funciona com mais de um chamado aberto (um botão para cada).
3. Senão (ou se é outro problema): toca no botão do problema (opções por tipo de equipamento), escreve
   algo se quiser, foto opcional, **Abrir chamado**.
4. Nome e e-mail ficam lembrados no navegador: da segunda vez são 2 toques (problema + Abrir chamado).
5. Tela de sucesso com o **nº do chamado**. A confirmação chega por e-mail como antes.

- Código que não existe no inventário: “Etiqueta não cadastrada” e botão para o formulário comum; o chamado
  chega para o TI com `[Etiqueta TI-xxxx não cadastrada]` na descrição.
- Equipamento desativado: aviso e formulário comum.
- Técnico logado que lê a etiqueta: atalho **Ver ficha e histórico** no topo (na ficha estão os botões
  Iniciar/Concluir dos chamados abertos daquele equipamento).
