-- 0012 — Grupos/filas da equipe de TI (fase 04): ex.: "Infra", "Sistemas". Um chamado pode ficar com um grupo
-- (além do responsável); cada técnico vê os chamados dos grupos de que é membro na visão "Meus grupos".
-- Só acrescenta. Grupo não se apaga: desativar tira das listas e mantém o histórico dos chamados.

CREATE TABLE grupos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE COLLATE NOCASE,
    descricao TEXT,
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL,
    criado_por TEXT,
    atualizado_em TEXT
);

CREATE TABLE grupo_membros (
    grupo_id INTEGER NOT NULL REFERENCES grupos (id),
    login TEXT NOT NULL,
    desde TEXT NOT NULL,
    PRIMARY KEY (grupo_id, login)
);
CREATE INDEX idx_grupo_membros_login ON grupo_membros (login);

ALTER TABLE chamados ADD COLUMN grupo_id INTEGER REFERENCES grupos (id);
CREATE INDEX idx_chamados_grupo ON chamados (grupo_id);

-- Mudar o grupo também avisa a fila ao vivo (o gatilho da 0007 só olha status/responsável/prioridade/...).
CREATE TRIGGER eventos_chamado_grupo AFTER UPDATE OF grupo_id ON chamados
BEGIN
    INSERT INTO eventos_ti (tipo, chamado_id, quando) VALUES ('mudou', NEW.id, strftime('%Y-%m-%d %H:%M:%S', 'now'));
    UPDATE chamados SET atualizado_em = strftime('%Y-%m-%d %H:%M:%S', 'now') WHERE id = NEW.id;
END;
