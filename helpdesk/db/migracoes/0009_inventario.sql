-- 0009 — Inventário completo (fase 03): dados de compra do equipamento, anexos (nota fiscal, fotos), histórico de
-- movimentação (setor/responsável/local), manutenção preventiva com lembrete e controle de suprimentos (toner etc.).
-- Só acrescenta colunas e tabelas: nada antigo muda.

ALTER TABLE equipamentos ADD COLUMN patrimonio TEXT;
ALTER TABLE equipamentos ADD COLUMN fornecedor TEXT;
ALTER TABLE equipamentos ADD COLUMN nota_fiscal TEXT;          -- número da NF
ALTER TABLE equipamentos ADD COLUMN custo_centavos INTEGER;     -- R$ em centavos (sem erro de arredondamento)
ALTER TABLE equipamentos ADD COLUMN data_compra TEXT;           -- AAAA-MM-DD
ALTER TABLE equipamentos ADD COLUMN vida_util_meses INTEGER;

-- Nota fiscal, foto do equipamento, laudo (PDF ou imagem). Arquivo na pasta uploads, nome aleatório.
CREATE TABLE equipamento_anexos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL REFERENCES equipamentos (codigo),
    arquivo TEXT NOT NULL,
    nome_original TEXT,
    tamanho INTEGER,
    tipo TEXT NOT NULL CHECK (tipo IN ('imagem', 'pdf')),
    criado_em TEXT NOT NULL,
    criado_por TEXT,
    excluido_em TEXT,
    excluido_por TEXT
);
CREATE INDEX idx_eq_anexos ON equipamento_anexos (codigo, id);

-- Histórico de movimentação: gravado sozinho quando setor, responsável ou local mudam (formulário ou CSV).
CREATE TABLE equipamento_movimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL REFERENCES equipamentos (codigo),
    campo TEXT NOT NULL CHECK (campo IN ('setor', 'responsavel', 'local')),
    de TEXT,
    para TEXT,
    quando TEXT NOT NULL,
    por TEXT
);
CREATE INDEX idx_eq_movimentos ON equipamento_movimentos (codigo, id);

-- Manutenção preventiva (ex.: limpeza da impressora a cada 90 dias). Próxima = ultima_em (ou criado_em) + intervalo.
CREATE TABLE manutencao_planos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL REFERENCES equipamentos (codigo),
    descricao TEXT NOT NULL,
    intervalo_dias INTEGER NOT NULL CHECK (intervalo_dias BETWEEN 1 AND 3650),
    ultima_em TEXT,                  -- AAAA-MM-DD da última vez feita
    ativo INTEGER NOT NULL DEFAULT 1,
    alertado_em TEXT,                -- já entrou no e-mail do TI (zera quando é feita)
    criado_em TEXT NOT NULL,
    criado_por TEXT
);
CREATE INDEX idx_manutencao_planos ON manutencao_planos (codigo);

CREATE TABLE manutencao_registros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plano_id INTEGER NOT NULL REFERENCES manutencao_planos (id),
    codigo TEXT NOT NULL,
    feita_em TEXT NOT NULL,          -- AAAA-MM-DD
    por TEXT,
    nota TEXT,
    criado_em TEXT NOT NULL
);
CREATE INDEX idx_manutencao_registros ON manutencao_registros (codigo, id);

-- Suprimentos em estoque (toner, cilindro, papel...). estoque cai a cada saída; alerta quando estoque <= mínimo.
CREATE TABLE suprimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    unidade TEXT NOT NULL DEFAULT 'un',
    estoque INTEGER NOT NULL DEFAULT 0,
    minimo INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    alertado_em TEXT,                -- já avisado como "estoque baixo" (zera quando volta acima do mínimo)
    criado_em TEXT NOT NULL
);

-- Entrada (+) e saída (-). Saída com equipamento = consumo daquela impressora.
CREATE TABLE suprimento_movimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suprimento_id INTEGER NOT NULL REFERENCES suprimentos (id),
    quantidade INTEGER NOT NULL CHECK (quantidade <> 0),
    equipamento_codigo TEXT,
    quando TEXT NOT NULL,
    por TEXT,
    nota TEXT
);
CREATE INDEX idx_suprimento_mov ON suprimento_movimentos (suprimento_id, id);
CREATE INDEX idx_suprimento_mov_eq ON suprimento_movimentos (equipamento_codigo, quando);
