-- 0013 — Agente das máquinas (fase 05): códigos de registro, dispositivos (com a chave pública de cada um), nonces
-- usados (anti-replay), histórico de mudanças, alertas proativos, versões publicadas do agente e a chave do servidor.
-- Só acrescenta tabelas. Esta fase só LÊ as máquinas: nenhuma tabela de comandos ainda (fase 06).

-- Código de registro: 'unico' (uma máquina, validade curta) ou 'lote' (várias máquinas, ex.: script de instalação
-- em massa; revogável). No banco só o SHA-256 do código: ele aparece uma vez na tela, ao gerar.
CREATE TABLE agente_registros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL CHECK (tipo IN ('unico', 'lote')),
    codigo_hash TEXT NOT NULL UNIQUE,
    final TEXT NOT NULL,              -- 4 últimos caracteres, para reconhecer na lista
    rotulo TEXT,
    usos_max INTEGER NOT NULL CHECK (usos_max BETWEEN 1 AND 500),
    usos INTEGER NOT NULL DEFAULT 0,
    expira_em TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    criado_por TEXT,
    revogado_em TEXT,
    revogado_por TEXT
);

CREATE TABLE dispositivos (
    id TEXT PRIMARY KEY,              -- aleatório, gerado pelo servidor no registro
    chave_publica TEXT NOT NULL UNIQUE,
    registro_id INTEGER REFERENCES agente_registros (id),
    hostname TEXT NOT NULL,
    equipamento_codigo TEXT UNIQUE REFERENCES equipamentos (codigo),  -- um equipamento ↔ um dispositivo
    vinculado_em TEXT,
    vinculado_por TEXT,
    versao_agente TEXT,
    ultimo_ip TEXT,
    ultima_vida TEXT,                 -- último sinal de vida (a cada ~1 min)
    vida TEXT,                        -- JSON da última vida (uptime, RAM, discos, IPs)
    ultimo_inventario TEXT,
    inventario TEXT,                  -- JSON do último inventário completo (já validado e cortado)
    -- colunas copiadas do inventário para filtrar e buscar sem abrir o JSON
    serie TEXT,
    fabricante TEXT,
    modelo TEXT,
    so TEXT,
    usuario TEXT,
    disco_livre_pct REAL,             -- menor % livre entre os discos fixos
    antivirus_ok INTEGER,             -- 1 ativo e atualizado, 0 problema, NULL sem informação
    criado_em TEXT NOT NULL,
    revogado_em TEXT,
    revogado_por TEXT
);
CREATE INDEX idx_dispositivos_vida ON dispositivos (ultima_vida);
CREATE INDEX idx_dispositivos_serie ON dispositivos (serie);

-- Nonces já usados (por dispositivo) dentro da janela de relógio: o mesmo pedido assinado não vale duas vezes.
CREATE TABLE agente_nonces (
    dispositivo_id TEXT NOT NULL,
    nonce TEXT NOT NULL,
    quando TEXT NOT NULL,
    PRIMARY KEY (dispositivo_id, nonce)
);
CREATE INDEX idx_agente_nonces_quando ON agente_nonces (quando);

-- Histórico de mudanças da máquina, em linguagem simples ("RAM 8 → 16 GB", "IP mudou").
CREATE TABLE dispositivo_mudancas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dispositivo_id TEXT NOT NULL REFERENCES dispositivos (id),
    quando TEXT NOT NULL,
    campo TEXT NOT NULL,
    de TEXT,
    para TEXT,
    texto TEXT NOT NULL
);
CREATE INDEX idx_dispositivo_mudancas ON dispositivo_mudancas (dispositivo_id, id);

-- Alertas proativos: UM aberto por (dispositivo, regra). Fecha sozinho quando a condição some (com folga), e o
-- chamado automático (opcional por regra) sai só quando o alerta abre.
CREATE TABLE dispositivo_alertas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dispositivo_id TEXT NOT NULL REFERENCES dispositivos (id),
    regra TEXT NOT NULL,
    texto TEXT NOT NULL,
    aberto_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    fechado_em TEXT,
    chamado_id INTEGER REFERENCES chamados (id)
);
CREATE UNIQUE INDEX idx_dispositivo_alerta_aberto ON dispositivo_alertas (dispositivo_id, regra) WHERE fechado_em IS NULL;

-- Versões do agente enviadas pelo admin. O pacote (zip) fica em uploads/agente/; a assinatura é a da chave de
-- publicação (que não fica no servidor). alvo = 1 na versão que as máquinas devem instalar (no máximo uma).
CREATE TABLE agente_versoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    versao TEXT NOT NULL UNIQUE,
    arquivo TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    tamanho INTEGER NOT NULL,
    manifesto TEXT NOT NULL,          -- JSON exatamente como foi assinado
    assinatura TEXT NOT NULL,
    notas TEXT,
    alvo INTEGER NOT NULL DEFAULT 0,
    enviada_em TEXT NOT NULL,
    enviada_por TEXT,
    retirada_em TEXT
);
CREATE UNIQUE INDEX idx_agente_versao_alvo ON agente_versoes (alvo) WHERE alvo = 1;

-- Chave do servidor (assina as respostas da API). Gerada no primeiro uso, a não ser que AGENTE_CHAVE_SERVIDOR esteja
-- no .env. Fica no banco porque o banco é o que o painel copia na troca teste → produção (ADR 0012).
CREATE TABLE agente_chave_servidor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    privada TEXT NOT NULL,
    publica TEXT NOT NULL,
    criada_em TEXT NOT NULL
);
