-- 0007 — Console do TI (fase 03): prioridade, responsável, SLA (políticas, horário comercial, feriados, pausas),
-- seguidores, tempo gasto, filtros salvos, respostas prontas, regras de automação, incidentes ligados a equipamentos
-- e a fila de eventos da atualização ao vivo (SSE). Só acrescenta; os campos novos dos chamados antigos são
-- preenchidos a partir do que já existia (primeira resposta, responsável, última atualização).

ALTER TABLE chamados ADD COLUMN prioridade TEXT NOT NULL DEFAULT 'normal'
    CHECK (prioridade IN ('baixa', 'normal', 'alta', 'critica'));
ALTER TABLE chamados ADD COLUMN prioridade_manual INTEGER NOT NULL DEFAULT 0;  -- 1: o TI ajustou; regra não mexe
ALTER TABLE chamados ADD COLUMN prioridade_motivo TEXT;       -- "Regra “3+ pessoas”", "Ajuste manual de Ana"
ALTER TABLE chamados ADD COLUMN responsavel TEXT;             -- login do TI (NULL = não atribuído)
ALTER TABLE chamados ADD COLUMN primeira_resposta_em TEXT;    -- 1ª resposta pública ou início do atendimento
ALTER TABLE chamados ADD COLUMN atualizado_em TEXT;           -- última mudança/mensagem (coluna da fila)
ALTER TABLE chamados ADD COLUMN causa TEXT;                   -- categoria de causa, pedida ao concluir
ALTER TABLE chamados ADD COLUMN mesclado_em INTEGER REFERENCES chamados (id);  -- duplicado: nº do principal
ALTER TABLE chamados ADD COLUMN dividido_de INTEGER REFERENCES chamados (id);  -- nasceu de uma divisão
ALTER TABLE chamados ADD COLUMN sla_alertas TEXT;             -- estágios já avisados ("resposta:risco,...")

CREATE INDEX idx_chamados_responsavel ON chamados (responsavel);
CREATE INDEX idx_chamados_mesclado ON chamados (mesclado_em);

UPDATE chamados SET primeira_resposta_em = COALESCE(data_inicio,
    (SELECT MIN(m.criado_em) FROM mensagens m WHERE m.chamado_id = chamados.id AND m.tipo = 'ti'), data_conclusao);
UPDATE chamados SET atualizado_em = COALESCE(novidade_em, resposta_colab_em, data_conclusao, data_inicio, data_hora);
UPDATE chamados SET responsavel = (SELECT u.login FROM usuarios u WHERE u.nome = chamados.atendido_por LIMIT 1)
    WHERE atendido_por IS NOT NULL AND status IN ('Em Andamento', 'Aguardando Colaborador');

-- Pausas do SLA: enquanto "Aguardando colaborador" (a bola está com ele) e enquanto resolvido (se reabrir, o
-- relógio continua de onde parou). fim NULL = pausa aberta.
CREATE TABLE sla_pausas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    inicio TEXT NOT NULL,
    fim TEXT,
    motivo TEXT NOT NULL
);
CREATE INDEX idx_sla_pausas ON sla_pausas (chamado_id, inicio);
INSERT INTO sla_pausas (chamado_id, inicio, motivo)
    SELECT id, COALESCE(data_conclusao, data_hora), 'Concluído' FROM chamados WHERE status = 'Concluído';
INSERT INTO sla_pausas (chamado_id, inicio, motivo)
    SELECT c.id, COALESCE((SELECT MAX(m.criado_em) FROM mensagens m WHERE m.chamado_id = c.id AND m.tipo = 'evento'),
                          c.data_inicio, c.data_hora), 'Aguardando Colaborador'
    FROM chamados c WHERE c.status = 'Aguardando Colaborador';

-- Política de SLA em minutos ÚTEIS (horário comercial). categoria '' = qualquer categoria.
CREATE TABLE sla_politicas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prioridade TEXT NOT NULL CHECK (prioridade IN ('baixa', 'normal', 'alta', 'critica')),
    categoria TEXT NOT NULL DEFAULT '',
    resposta_min INTEGER NOT NULL CHECK (resposta_min > 0),
    resolucao_min INTEGER NOT NULL CHECK (resolucao_min > 0),
    UNIQUE (prioridade, categoria)
);
INSERT INTO sla_politicas (prioridade, categoria, resposta_min, resolucao_min) VALUES
    ('critica', '', 30, 240),
    ('alta', '', 60, 480),
    ('normal', '', 240, 1440),
    ('baixa', '', 480, 2400);

CREATE TABLE feriados (
    data TEXT PRIMARY KEY,                     -- AAAA-MM-DD
    nome TEXT NOT NULL
);

-- Configurações do TI (horário comercial, solução obrigatória, causas...). valor em JSON.
CREATE TABLE configuracoes (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL,
    atualizado_em TEXT,
    atualizado_por TEXT
);

CREATE TABLE seguidores (
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    login TEXT NOT NULL,
    desde TEXT NOT NULL,
    PRIMARY KEY (chamado_id, login)
);

CREATE TABLE tempo_gasto (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    login TEXT NOT NULL,
    minutos INTEGER NOT NULL CHECK (minutos > 0),
    nota TEXT,
    quando TEXT NOT NULL
);
CREATE INDEX idx_tempo_chamado ON tempo_gasto (chamado_id);

CREATE TABLE filtros_salvos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL,
    nome TEXT NOT NULL,
    consulta TEXT NOT NULL,                    -- query string da fila (só os parâmetros conhecidos)
    criado_em TEXT NOT NULL,
    UNIQUE (login, nome)
);

-- Respostas prontas. dono NULL = da equipe (só o admin edita); dono = login (só a pessoa vê e edita).
CREATE TABLE macros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titulo TEXT NOT NULL,
    texto TEXT NOT NULL,
    interna INTEGER NOT NULL DEFAULT 0,        -- 1: entra como nota interna
    status_depois TEXT,                        -- muda a situação junto (ex.: Aguardando Colaborador)
    dono TEXT,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT,
    excluido_em TEXT
);
INSERT INTO macros (titulo, texto, interna, status_depois, dono, criado_em) VALUES
    ('Pedir mais detalhes', 'Olá, {primeiro_nome}! Para resolver, preciso de mais um detalhe: o que aparece na tela quando o problema acontece? Se puder, mande uma foto.', 0, 'Aguardando Colaborador', NULL, strftime('%Y-%m-%d %H:%M:%S', 'now')),
    ('Já estou indo aí', 'Olá, {primeiro_nome}! Já estou indo ver o {equipamento}.', 0, 'Em Andamento', NULL, strftime('%Y-%m-%d %H:%M:%S', 'now')),
    ('Reiniciar e testar', 'Olá, {primeiro_nome}! Pode reiniciar o {equipamento} e testar de novo? Se continuar, responda aqui que eu sigo com você.', 0, 'Aguardando Colaborador', NULL, strftime('%Y-%m-%d %H:%M:%S', 'now'));

-- Regras de automação: condicoes e acoes em JSON (servicos/automacao.py). Cada regra age uma vez por chamado.
CREATE TABLE regras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    ativo INTEGER NOT NULL DEFAULT 1,
    ordem INTEGER NOT NULL DEFAULT 100,
    condicoes TEXT NOT NULL,
    acoes TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    criado_por TEXT,
    atualizado_em TEXT,
    excluido_em TEXT
);
INSERT INTO regras (nome, ordem, condicoes, acoes, criado_em, criado_por) VALUES
    ('3 ou mais pessoas com o mesmo problema', 10, '{"pessoas_min": 3}', '{"prioridade": "alta"}',
     strftime('%Y-%m-%d %H:%M:%S', 'now'), 'sistema');
CREATE TABLE regra_execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    regra_id INTEGER NOT NULL REFERENCES regras (id),
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    quando TEXT NOT NULL,
    resumo TEXT NOT NULL,                      -- "atribuído a ana; prioridade Alta"
    motivo TEXT NOT NULL,                      -- "3+ pessoas (agora 3)"
    UNIQUE (regra_id, chamado_id)
);

-- Incidentes = avisos da fase 02 com equipamentos afetados e opção de não aparecer no portal.
ALTER TABLE avisos ADD COLUMN publico INTEGER NOT NULL DEFAULT 1;
ALTER TABLE avisos ADD COLUMN resolvido_em TEXT;
CREATE TABLE aviso_equipamentos (
    aviso_id INTEGER NOT NULL REFERENCES avisos (id),
    codigo TEXT NOT NULL,
    PRIMARY KEY (aviso_id, codigo)
);
CREATE INDEX idx_aviso_equipamentos_codigo ON aviso_equipamentos (codigo);

-- Tarefas em segundo plano: a trava de quando rodou por último (produção e teste não rodam a mesma duas vezes).
CREATE TABLE tarefas_execucao (
    nome TEXT PRIMARY KEY,
    ultima TEXT NOT NULL
);

-- Fila de eventos da atualização ao vivo (SSE da fila do TI). Gatilhos: nenhum caminho de código esquece de avisar.
CREATE TABLE eventos_ti (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL,                        -- novo | mudou | colaborador | ti | nota | evento | mais_um
    chamado_id INTEGER NOT NULL,
    quando TEXT NOT NULL
);

CREATE TRIGGER eventos_chamado_novo AFTER INSERT ON chamados
BEGIN
    INSERT INTO eventos_ti (tipo, chamado_id, quando) VALUES ('novo', NEW.id, strftime('%Y-%m-%d %H:%M:%S', 'now'));
    UPDATE chamados SET atualizado_em = strftime('%Y-%m-%d %H:%M:%S', 'now') WHERE id = NEW.id;
END;

CREATE TRIGGER eventos_chamado_mudou AFTER UPDATE OF status, responsavel, prioridade, categoria, excluido_em,
    mesclado_em ON chamados
BEGIN
    INSERT INTO eventos_ti (tipo, chamado_id, quando) VALUES ('mudou', NEW.id, strftime('%Y-%m-%d %H:%M:%S', 'now'));
    UPDATE chamados SET atualizado_em = strftime('%Y-%m-%d %H:%M:%S', 'now') WHERE id = NEW.id;
END;

CREATE TRIGGER eventos_mensagem AFTER INSERT ON mensagens
BEGIN
    INSERT INTO eventos_ti (tipo, chamado_id, quando) VALUES (NEW.tipo, NEW.chamado_id,
                                                              strftime('%Y-%m-%d %H:%M:%S', 'now'));
    UPDATE chamados SET atualizado_em = strftime('%Y-%m-%d %H:%M:%S', 'now') WHERE id = NEW.chamado_id;
END;

CREATE TRIGGER eventos_mais_um AFTER INSERT ON chamado_mais_um
BEGIN
    INSERT INTO eventos_ti (tipo, chamado_id, quando) VALUES ('mais_um', NEW.chamado_id,
                                                              strftime('%Y-%m-%d %H:%M:%S', 'now'));
    UPDATE chamados SET atualizado_em = strftime('%Y-%m-%d %H:%M:%S', 'now') WHERE id = NEW.chamado_id;
END;
