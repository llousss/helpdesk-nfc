"""0004 — Copia para a tabela `anexos` os arquivos que os chamados antigos guardavam em imagem_filename/video_filename.

As colunas antigas não são alteradas. O mesmo arquivo em dois chamados (edição manual) aparece nos dois, como na V1;
repetido no mesmo chamado entra uma vez só. Nome com caminho é reduzido ao nome do arquivo, como a rota de download já fazia.
"""
import os


def aplicar(conn):
    vistos = {(r[0], r[1]) for r in conn.execute('SELECT chamado_id, arquivo FROM anexos')}
    linhas = conn.execute('SELECT id, data_hora, imagem_filename, video_filename FROM chamados ORDER BY id').fetchall()
    for chamado_id, data_hora, imagens, videos in linhas:
        for tipo, coluna in (('imagem', imagens), ('video', videos)):
            for nome in (coluna or '').split(';'):
                nome = os.path.basename(nome.strip())
                if not nome or (chamado_id, nome) in vistos:
                    continue
                vistos.add((chamado_id, nome))
                conn.execute('INSERT INTO anexos (chamado_id, arquivo, tipo, criado_em) VALUES (?, ?, ?, ?)',
                             (chamado_id, nome, tipo, data_hora or '1970-01-01 00:00:00'))
