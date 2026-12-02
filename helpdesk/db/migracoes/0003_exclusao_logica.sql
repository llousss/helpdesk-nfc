-- 0003 — Exclusão lógica de chamados e anexos.
-- Excluir não apaga mais a linha nem o arquivo: marca quem e quando. As listas ignoram o que foi excluído.
-- Os anexos ganham tabela própria (antes eram nomes separados por ';' em imagem_filename/video_filename).
-- As colunas antigas continuam sendo preenchidas, para a versão anterior do app seguir funcionando se for
-- preciso voltar atrás (ver docs/decisoes/0003-exclusao-logica.md).

ALTER TABLE chamados ADD COLUMN excluido_em TEXT;
ALTER TABLE chamados ADD COLUMN excluido_por TEXT;

CREATE TABLE anexos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chamado_id INTEGER NOT NULL REFERENCES chamados (id),
    arquivo TEXT NOT NULL,           -- nome do arquivo na pasta uploads (sem caminho)
    tipo TEXT NOT NULL CHECK (tipo IN ('imagem', 'video')),
    criado_em TEXT NOT NULL,
    excluido_em TEXT,
    excluido_por TEXT
);

CREATE UNIQUE INDEX idx_anexos_chamado_arquivo ON anexos (chamado_id, arquivo);
CREATE INDEX idx_anexos_arquivo ON anexos (arquivo);
CREATE INDEX idx_chamados_status ON chamados (status);
