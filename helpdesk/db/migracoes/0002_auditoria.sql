-- 0002 — Auditoria somente-inclusão, encadeada por hash (servicos/auditoria.py).
-- Cada linha guarda o hash da anterior e o próprio; editar ou apagar uma linha quebra a cadeia.
-- Os gatilhos impedem UPDATE/DELETE pelo próprio SQLite (quem tem o arquivo pode removê-los, mas aí a
-- verificação da cadeia acusa). O id é AUTOINCREMENT: ids nunca se repetem, e um buraco indica linha apagada.

CREATE TABLE auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quando TEXT NOT NULL,            -- UTC 'AAAA-MM-DD HH:MM:SS'
    usuario TEXT,                    -- login (ou 'sistema', 'painel', login tentado no caso de falha)
    papel TEXT,                      -- anonimo | colaborador | tecnico | gestor | admin | sistema | painel
    ip TEXT,
    acao TEXT NOT NULL,              -- ex.: chamado.status, chamado.excluir, equipe.criar, login.falha
    alvo_tipo TEXT,                  -- chamado | equipamento | usuario | anexo
    alvo_id TEXT,
    antes TEXT,                      -- JSON resumido (só os campos que mudaram; nunca senha)
    depois TEXT,
    hash_anterior TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE
);

CREATE INDEX idx_auditoria_alvo ON auditoria (alvo_tipo, alvo_id);
CREATE INDEX idx_auditoria_quando ON auditoria (quando);

CREATE TRIGGER auditoria_sem_update BEFORE UPDATE ON auditoria
BEGIN
    SELECT RAISE(ABORT, 'auditoria é somente-inclusão: não pode ser alterada');
END;

CREATE TRIGGER auditoria_sem_delete BEFORE DELETE ON auditoria
BEGIN
    SELECT RAISE(ABORT, 'auditoria é somente-inclusão: não pode ser apagada');
END;
