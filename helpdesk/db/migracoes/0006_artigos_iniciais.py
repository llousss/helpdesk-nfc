"""0006 — Rascunhos iniciais da base de conhecimento (NÃO publicados).

Textos genéricos para o TI revisar (nome da rede Wi-Fi, ramal, caminho do ERP) e publicar na tela
Base de conhecimento. Só entram se ainda não existir artigo com o mesmo slug.
"""
from datetime import UTC, datetime

ARTIGOS = (
    ('como-conectar-no-wi-fi', 'Como conectar no Wi-Fi da empresa', 'internet',
     'Passo a passo para colocar o celular ou o notebook na rede sem fio.',
     'wifi, wi-fi, rede sem fio, internet, conectar, senha do wifi',
     'Abra as configurações de Wi-Fi do aparelho.\n'
     'Escolha a rede da empresa (peça o nome certo ao TI se houver mais de uma).\n'
     'Digite a senha com cuidado: maiúsculas e minúsculas fazem diferença.\n'
     'Espere aparecer "Conectado". Se pedir para aceitar um certificado, toque em Aceitar/Confiar.\n'
     'Dica: se a rede não aparece, desligue e ligue o Wi-Fi do aparelho e chegue mais perto do roteador.'),
    ('impressora-papel-atolado', 'Impressora mostra "papel atolado"', 'impressora',
     'Como tirar a folha presa sem estragar a impressora.',
     'papel atolado, papel preso, enroscou, atolamento, impressora travada',
     'Desligue a impressora no botão e espere 10 segundos.\n'
     'Abra a tampa indicada no visor (frente ou trás) e puxe a folha devagar, com as duas mãos, no sentido do papel.\n'
     'Confira se não ficou pedaço rasgado lá dentro.\n'
     'Arrume o papel na bandeja: sem dobras e sem passar da marca de limite.\n'
     'Feche as tampas e ligue de novo.\n'
     'Dica: se a mensagem continuar sem papel nenhum preso, abra um chamado pela etiqueta da impressora.'),
    ('computador-lento', 'Computador lento ou travando', 'computador',
     'O que tentar antes de abrir chamado quando o computador está pesado.',
     'lento, travando, travado, pesado, demorando, congelou',
     'Salve o que estiver fazendo.\n'
     'Feche os programas e abas do navegador que não está usando.\n'
     'Reinicie o computador (Iniciar > Ligar/Desligar > Reiniciar), não só bloquear a tela.\n'
     'Depois de reiniciar, abra só o que precisa e veja se melhorou.\n'
     'Dica: se travar sempre no mesmo programa (ex.: ERP), diga qual no chamado.'),
    ('esqueci-a-senha', 'Esqueci a senha / senha bloqueada', 'acesso',
     'Como pedir para o TI liberar o acesso.',
     'senha, bloqueada, esqueci, acesso, login, usuario bloqueado, expirou',
     'Não tente várias senhas seguidas: o usuário pode bloquear.\n'
     'Abra um chamado na categoria Acesso / senha dizendo qual sistema (Windows, e-mail, ERP).\n'
     'O TI responde pelo próprio chamado com o próximo passo.\n'
     'Dica: nunca mande a senha nova por WhatsApp ou e-mail; troque no primeiro acesso.'),
)


def aplicar(conn):
    agora = datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')
    existentes = {r[0] for r in conn.execute('SELECT slug FROM artigos')}
    for slug, titulo, categoria, resumo, palavras, passos in ARTIGOS:
        if slug in existentes:
            continue
        conn.execute('INSERT INTO artigos (slug, titulo, resumo, passos, categoria, palavras, publicado, criado_em, '
                     "criado_por) VALUES (?, ?, ?, ?, ?, ?, 0, ?, 'sistema')",
                     (slug, titulo, resumo, passos, categoria, palavras, agora))
