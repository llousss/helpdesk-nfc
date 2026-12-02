-- 0005 — Portal do colaborador (fase 02): contas por e-mail com código, conversa no chamado, avaliação,
-- base de conhecimento e avisos do TI. Só acrescenta tabelas, colunas e índices (nada antigo é alterado).
-- Os chamados antigos ficam ligados à conta pelo e-mail (lower(email)), sem copiar nada.

CREATE TABLE colaboradores (
    email TEXT PRIMARY KEY,                    -- sempre minúsculo; é a identidade da conta
    nome TEXT NOT NULL,
    setor TEXT,
    ativo INTEGER NOT NULL DEFAULT 1,
    versao INTEGER NOT NULL DEFAULT 1,         -- "sair de todos os aparelhos" incrementa: derruba as sessões
    confirmado INTEGER NOT NULL DEFAULT 0,     -- conferiu nome e setor no primeiro acesso
    notif_email INTEGER NOT NULL DEFAULT 1,    -- avisos do chamado por e-mail (o código de acesso sempre vai)
    notif_wpp INTEGER NOT NULL DEFAULT 0,      -- WhatsApp opcional (liga na fase 07)
    telefone TEXT,
    criado_em TEXT NOT NULL,
    ultimo_acesso TEXT
);

-- Código de 6 dígitos por e-mail: só o HMAC (SECRET_KEY) fica guardado.
CREATE TABLE codigos_acesso (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    hash TEXT NOT NULL,
    ip TEXT,
    criado_em TEXT NOT NULL,                   -- UTC 'AAAA-MM-DD HH:MM:SS'
    expira_em TEXT NOT NULL,
    tentativas INTEGER NOT NULL DEFAULT 0,
    usado INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_codigos_email ON codigos_acesso (email, criado_em);
CREATE INDEX idx_codigos_ip ON codigos_acesso (ip, criado_em);

ALTER TABLE chamados ADD COLUMN categoria TEXT;            -- computador | impressora | internet | sistemas | ...
ALTER TABLE chamados ADD COLUMN novidade_em TEXT;          -- última coisa que o colaborador ainda não viu
ALTER TABLE chamados ADD COLUMN resposta_colab_em TEXT;    -- última mensagem do colaborador (aviso na fila do TI)
ALTER TABLE chamados ADD COLUMN resposta_ti_em TEXT;       -- última resposta do TI ao colaborador
ALTER TABLE chamados ADD COLUMN fechado_em TEXT;           -- Concluído + confirmado (ou fechado sozinho em N dias)
ALTER TABLE chamados ADD COLUMN fechado_auto INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chamados ADD COLUMN reaberturas INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chamados ADD COLUMN avaliacao INTEGER CHECK (avaliacao IS NULL OR avaliacao BETWEEN 1 AND 5);
ALTER TABLE chamados ADD COLUMN avaliacao_comentario TEXT;
ALTER TABLE chamados ADD COLUMN avaliado_em TEXT;
ALTER TABLE chamados ADD COLUMN aviso_id INTEGER REFERENCES avisos (id);
CREATE INDEX idx_chamados_email ON chamados (lower(email));
CREATE INDEX idx_mais_um_email ON chamado_mais_um (lower(email));

-- Conversa: resposta ao colaborador, mensagem dele, nota interna do TI (nunca sai para o colaborador) e eventos
-- (mudança de situação, contada em linguagem simples na linha do tempo).
CREATE TABLE mensagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    tipo TEXT NOT NULL CHECK (tipo IN ('colaborador', 'ti', 'nota', 'evento')),
    autor TEXT,                                -- nome mostrado
    autor_id TEXT,                             -- e-mail do colaborador ou login do TI ('sistema' nos automáticos)
    texto TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    excluido_em TEXT,
    excluido_por TEXT
);
CREATE INDEX idx_mensagens_chamado ON mensagens (chamado_id, id);

ALTER TABLE anexos ADD COLUMN mensagem_id INTEGER REFERENCES mensagens (id);
ALTER TABLE anexos ADD COLUMN nome_original TEXT;
ALTER TABLE anexos ADD COLUMN tamanho INTEGER;
ALTER TABLE anexos ADD COLUMN interno INTEGER NOT NULL DEFAULT 0;   -- anexo de nota interna: só o TI vê

-- Ponto azul de novidade: quando cada pessoa viu o chamado pela última vez.
CREATE TABLE leituras (
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    email TEXT NOT NULL,
    visto_em TEXT NOT NULL,
    PRIMARY KEY (chamado_id, email)
);

-- Base de conhecimento. passos: um passo por linha; "[foto 2]" põe a 2ª imagem no passo; "Dica: ..." vira destaque.
CREATE TABLE artigos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    titulo TEXT NOT NULL,
    resumo TEXT,
    passos TEXT NOT NULL,
    categoria TEXT,
    palavras TEXT,                             -- sinônimos para a busca ("papel preso, enroscou")
    publicado INTEGER NOT NULL DEFAULT 0,
    ajudou INTEGER NOT NULL DEFAULT 0,
    nao_ajudou INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL,
    criado_por TEXT,
    atualizado_em TEXT,
    atualizado_por TEXT,
    excluido_em TEXT
);
CREATE TABLE artigo_imagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    artigo_id INTEGER NOT NULL REFERENCES artigos (id),
    arquivo TEXT NOT NULL,
    nome_original TEXT,
    criado_em TEXT NOT NULL,
    excluido_em TEXT
);
CREATE INDEX idx_artigo_imagens ON artigo_imagens (artigo_id, id);
CREATE TABLE artigo_votos (
    artigo_id INTEGER NOT NULL REFERENCES artigos (id),
    eleitor TEXT NOT NULL,                     -- e-mail da conta ou identificador aleatório do navegador
    voto INTEGER NOT NULL CHECK (voto IN (0, 1)),
    criado_em TEXT NOT NULL,
    PRIMARY KEY (artigo_id, eleitor)
);

-- Avisos do TI no topo do portal ("ERP lento desde 9h, já estamos vendo"). A fase 03 liga incidentes a eles.
CREATE TABLE avisos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titulo TEXT NOT NULL,
    texto TEXT,
    nivel TEXT NOT NULL DEFAULT 'aviso' CHECK (nivel IN ('info', 'aviso', 'critico')),
    criado_em TEXT NOT NULL,
    criado_por TEXT,
    atualizado_em TEXT,
    encerrado_em TEXT,
    encerrado_por TEXT
);
