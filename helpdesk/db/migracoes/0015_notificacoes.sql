-- 0015 — Central de notificações (fase 07). Só acrescenta tabelas e colunas.
--
-- notificacoes: fila persistente, UMA linha por mensagem que vai sair (e-mail ou WhatsApp). Várias mudanças no mesmo
-- chamado para a mesma pessoa e o mesmo canal em poucos minutos viram partes da mesma linha (agrupamento); quem envia
-- é a tarefa em segundo plano, com retentativa e espera crescente.
CREATE TABLE notificacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canal TEXT NOT NULL CHECK (canal IN ('email', 'wpp')),
    destino TEXT NOT NULL,                -- e-mail (minúsculo) ou telefone só com dígitos
    chamado_id INTEGER,                   -- NULL: aviso sem chamado (código de acesso, convite, alerta do TI)
    chave_grupo TEXT,                     -- canal|destino|chamado: NULL = não agrupa
    partes TEXT NOT NULL,                 -- JSON: [{evento, assunto, corpo, quando}], na ordem em que chegaram
    marca TEXT,                           -- 'codigo' / 'conta': pode sair fora de EMAIL_DOMINIOS (ver Correio)
    urgente INTEGER NOT NULL DEFAULT 0,   -- ignora o horário de silêncio e o tempo de agrupamento
    estado TEXT NOT NULL DEFAULT 'pendente'
        CHECK (estado IN ('pendente', 'enviando', 'enviado', 'registrado', 'falhou', 'cancelado')),
    tentativas INTEGER NOT NULL DEFAULT 0,
    liberar_em TEXT NOT NULL,             -- não sai antes disso (agrupamento, silêncio, espera da retentativa)
    limite_grupo TEXT,                    -- o agrupamento nunca segura a mensagem depois disso
    reservado_em TEXT,                    -- 'enviando' parado há muito tempo volta para a fila
    ultimo_erro TEXT,
    criado_em TEXT NOT NULL,
    enviado_em TEXT
);
CREATE INDEX idx_notificacoes_fila ON notificacoes (estado, liberar_em);
CREATE INDEX idx_notificacoes_grupo ON notificacoes (chave_grupo, estado);

-- Deduplicação: a mesma mensagem (canal, destino, evento, chamado, texto) pedida de novo em poucos minutos (clique
-- duplo, duas instâncias) é ignorada. Só o hash fica guardado; a limpeza diária apaga os antigos.
CREATE TABLE notificacoes_dedup (
    hash TEXT PRIMARY KEY,
    criado_em TEXT NOT NULL
);

-- Sino na barra (canal "interno"): para o TI (login) e para o colaborador (e-mail).
CREATE TABLE notificacoes_internas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    para TEXT NOT NULL,                   -- 'ti:<login>' ou 'colab:<email>'
    chamado_id INTEGER,
    evento TEXT NOT NULL,
    titulo TEXT NOT NULL,
    texto TEXT,
    link TEXT,                            -- caminho interno (/admin/chamado/12), nunca URL de fora
    vezes INTEGER NOT NULL DEFAULT 1,     -- agrupamento: novidades seguidas do mesmo chamado somam aqui
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    lido_em TEXT
);
CREATE INDEX idx_notif_internas_para ON notificacoes_internas (para, lido_em, atualizado_em);

-- Preferências (JSON: {"eventos": {"resposta": ["email", "wpp", "interno"], ...}, "silencio": ["22:00", "07:00"],
-- "resumo_diario": true}). NULL = padrão do sistema (servicos/preferencias.py).
ALTER TABLE colaboradores ADD COLUMN notif_prefs TEXT;
ALTER TABLE usuarios ADD COLUMN notif_prefs TEXT;
