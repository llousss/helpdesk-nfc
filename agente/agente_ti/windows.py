"""O que as ações remotas fazem no Windows (fase 06). SÓ comandos fixos: nenhum texto vindo da rede vira comando.

Os únicos valores que entram nos scripts são os já validados por acoes.validar (MAC em AA-BB-..., IPv4 reescrito pelo
`ipaddress`, prefixo inteiro). O texto da mensagem na tela vai pela API do Windows (WTSSendMessageW), nunca por linha
de comando. Os testes trocam esta classe por um executor falso (nada roda na máquina).
"""
import base64
import ctypes
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from ctypes import wintypes

SEM_JANELA = 0x08000000  # CREATE_NO_WINDOW
TAREFA_DESINSTALAR = 'AgenteTI-Desinstalar'
RE_MAC = re.compile(r'^[0-9A-F]{2}(-[0-9A-F]{2}){5}$')
LIMITE_PARTE = 400 * 1024
TITULO = 'Suporte TI'


class ErroExecucao(Exception):
    """O comando do Windows falhou: a mensagem vai (cortada) para o resultado da ação."""


def _texto(dados):
    if not dados:
        return ''
    for cod in ('utf-8', 'oem' if sys.platform == 'win32' else 'latin-1'):
        try:
            return dados.decode(cod)
        except (UnicodeDecodeError, LookupError):
            continue
    return dados.decode('latin-1', errors='replace')


def _mac(mac):
    m = str(mac or '').upper().replace(':', '-')
    if not RE_MAC.fullmatch(m):
        raise ErroExecucao('MAC inválido.')
    return m


def _ip(valor):
    return str(ipaddress.IPv4Address(str(valor)))


def _sem_clixml(texto):
    """Com -EncodedCommand o PowerShell manda progresso/erros no stderr em CLIXML ("#< CLIXML <Objs ..."): para a
    mensagem de erro, só o texto legível."""
    if '#< CLIXML' not in texto:
        return texto
    partes = re.findall(r'<S S="Error">(.*?)</S>', texto, re.S)
    return ' '.join(p.replace('_x000D__x000A_', ' ') for p in partes).strip()


class Windows:
    def _executar(self, args, timeout=120, entrada=None):
        try:
            r = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=SEM_JANELA,  # noqa: S603
                               input=entrada, check=False)  # lista fixa de argumentos (sem shell)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ErroExecucao(f'{args[0]} não rodou: {e}') from None
        return r.returncode, _texto(r.stdout).strip(), _sem_clixml(_texto(r.stderr)).strip()

    def _rodar(self, args, timeout=120, entrada=None):
        cod, saida, erro = self._executar(args, timeout, entrada)
        return cod, (saida + ('\n' + erro if erro else '')).strip()

    def _ps(self, script, timeout=120):
        """-> só o stdout (é o que os scripts devolvem em JSON/texto). O stderr só vai para a mensagem de erro."""
        script = "$ProgressPreference = 'SilentlyContinue'\n" + script  # sem barra de progresso no stderr
        codificado = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        cod, saida, erro = self._executar(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                           'Bypass', '-EncodedCommand', codificado], timeout)
        if cod != 0:
            raise ErroExecucao((erro or saida)[-600:] or f'PowerShell terminou com código {cod}.')
        return saida

    # ------------------------------------------------------------ baixo risco

    def spooler(self, limpar_fila):
        limpar = ('$n = @(Get-ChildItem "$env:SystemRoot\\System32\\spool\\PRINTERS" -File -ErrorAction '
                  'SilentlyContinue).Count; Remove-Item "$env:SystemRoot\\System32\\spool\\PRINTERS\\*" -Force '
                  '-ErrorAction SilentlyContinue; "Arquivos apagados da fila: $n"') if limpar_fila else ''
        return self._ps("$ErrorActionPreference = 'Stop'\nStop-Service -Name Spooler -Force\n" + limpar +
                        "\nStart-Service -Name Spooler\n\"Spooler: $((Get-Service Spooler).Status)\"", 120)

    def adaptadores_dhcp(self):
        """Nomes dos adaptadores CONECTADOS com IPv4 em DHCP (sem eles, ipconfig /renew não renova nada)."""
        saida = self._ps("@(Get-NetIPInterface -AddressFamily IPv4 -Dhcp Enabled -ConnectionState Connected "
                         "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty InterfaceAlias) | "
                         "ConvertTo-Json -Compress", 60)
        try:
            nomes = json.loads(saida) if saida.strip() else []
        except ValueError:
            raise ErroExecucao('Não consegui listar os adaptadores em DHCP.') from None
        return [nomes] if isinstance(nomes, str) else [str(n) for n in nomes or ()]

    def dhcp_renovar(self):
        cod, saida = self._rodar(['ipconfig.exe', '/renew'], 120)
        if cod != 0:
            raise ErroExecucao(saida[-600:] or 'ipconfig /renew falhou.')
        return saida

    def dns_limpar(self):
        cod, saida = self._rodar(['ipconfig.exe', '/flushdns'], 60)
        if cod != 0:
            raise ErroExecucao(saida[-600:] or 'ipconfig /flushdns falhou.')
        return saida

    def gpupdate(self):
        cod, saida = self._rodar(['gpupdate.exe', '/force'], 300, entrada=b'N\nN\n')  # nunca aceita logoff/reinício
        if cod != 0:
            raise ErroExecucao(saida[-600:] or 'gpupdate falhou.')
        return saida

    # ------------------------------------------------------------ tela do usuário (WTSSendMessageW)

    def _sessoes_ativas(self):
        wts = ctypes.windll.wtsapi32

        class _Info(ctypes.Structure):
            _fields_ = [('SessionId', wintypes.DWORD), ('pWinStationName', wintypes.LPWSTR), ('State', ctypes.c_int)]
        ptr, n = ctypes.POINTER(_Info)(), wintypes.DWORD()
        if not wts.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(ptr), ctypes.byref(n)):
            return []
        try:
            return [ptr[i].SessionId for i in range(n.value) if ptr[i].State == 0]  # WTSActive
        finally:
            wts.WTSFreeMemory(ptr)

    def mensagem(self, texto, segundos=0, perguntar=False):
        """Janela do Windows para quem está logado. -> 'sem_usuario' | 'ok' | 'sim' | 'nao' | 'tempo'."""
        if sys.platform != 'win32':  # pragma: no cover
            return 'sem_usuario'
        sessoes = self._sessoes_ativas()
        if not sessoes:
            return 'sem_usuario'
        estilo = (0x4 | 0x30) if perguntar else (0x0 | 0x40)  # MB_YESNO|ICONWARNING ou MB_OK|ICONINFORMATION
        estilo |= 0x1000 | 0x10000  # MB_SYSTEMMODAL | MB_SETFOREGROUND
        resposta = wintypes.DWORD()
        titulo = ctypes.create_unicode_buffer(TITULO)
        corpo = ctypes.create_unicode_buffer(texto)
        resultado = 'ok'
        for sid in sessoes[:1] if perguntar else sessoes:
            ok = ctypes.windll.wtsapi32.WTSSendMessageW(None, sid, titulo, len(TITULO.encode('utf-16-le')), corpo,
                                                         len(texto.encode('utf-16-le')),
                                                         estilo, int(segundos), ctypes.byref(resposta),
                                                         bool(perguntar))
            if not ok:
                raise ErroExecucao(f'Não consegui mostrar a mensagem (erro {ctypes.GetLastError()}).')
            if perguntar:
                resultado = {6: 'sim', 7: 'nao', 32000: 'tempo'}.get(resposta.value, 'tempo')
        return resultado

    def reiniciar(self, segundos=60):
        cod, saida = self._rodar(['shutdown.exe', '/r', '/t', str(int(segundos)), '/d', 'p:4:1', '/c',
                                  'Reinício pedido pelo TI. Salve seu trabalho.'], 30)
        if cod != 0:
            raise ErroExecucao(saida[-600:] or f'shutdown terminou com código {cod}.')
        return saida

    # ------------------------------------------------------------ diagnóstico

    def diagnostico(self, log_agente=None):
        """-> bytes de um .zip com textos curtos (rede, rotas, erros do Windows, discos, impressoras, log do agente)."""
        partes = {
            'rede.txt': lambda: self._rodar(['ipconfig.exe', '/all'], 60)[1],
            'rotas.txt': lambda: self._rodar(['route.exe', 'print', '-4'], 60)[1],
            'sistema.txt': lambda: self._ps('Get-ComputerInfo -Property CsName,WindowsProductName,OsVersion,'
                                            'OsLastBootUpTime,CsTotalPhysicalMemory,OsFreePhysicalMemory | Format-List'
                                            ' | Out-String -Width 200', 120),
            'eventos.txt': lambda: self._ps("Get-WinEvent -FilterHashtable @{ LogName = 'System', 'Application'; "
                                            'Level = 1, 2, 3; StartTime = (Get-Date).AddHours(-48) } -MaxEvents 150 '
                                            '-ErrorAction SilentlyContinue | Select-Object TimeCreated, LogName, '
                                            'ProviderName, Id, LevelDisplayName, @{n="Mensagem";e={($_.Message -split '
                                            '"`n")[0]}} | Format-Table -AutoSize -Wrap | Out-String -Width 220', 180),
            'discos.txt': lambda: self._ps('Get-Volume | Format-Table -AutoSize | Out-String -Width 200; '
                                           'Get-PhysicalDisk | Format-Table FriendlyName, MediaType, HealthStatus, '
                                           'OperationalStatus, Size -AutoSize | Out-String -Width 200', 120),
            'impressoras.txt': lambda: self._ps('Get-Service Spooler | Format-List | Out-String; Get-Printer | '
                                                'Format-Table Name, DriverName, PortName, PrinterStatus -AutoSize | '
                                                'Out-String -Width 220; Get-Printer | ForEach-Object { Get-PrintJob '
                                                '-PrinterName $_.Name -ErrorAction SilentlyContinue } | Format-Table '
                                                '-AutoSize | Out-String -Width 220', 120),
        }
        memoria = io.BytesIO()
        with zipfile.ZipFile(memoria, 'w', zipfile.ZIP_DEFLATED) as zf:
            for nome, funcao in partes.items():
                try:
                    texto = funcao()
                except ErroExecucao as e:
                    texto = f'(não consegui coletar: {e})'
                zf.writestr(nome, texto[-LIMITE_PARTE:])
            if log_agente and os.path.isfile(log_agente):
                with open(log_agente, 'rb') as f:
                    f.seek(max(0, os.path.getsize(log_agente) - LIMITE_PARTE))
                    zf.writestr('agente.log', f.read())
        return memoria.getvalue()

    # ------------------------------------------------------------ rede

    def _adaptador(self, mac):
        return (f"$ErrorActionPreference = 'Stop'\n$a = Get-NetAdapter | Where-Object {{ $_.MacAddress -eq '{_mac(mac)}' }}"
                " | Select-Object -First 1\nif (-not $a) { throw 'Adaptador não encontrado nesta máquina.' }\n"
                '$i = $a.ifIndex\n')

    def rede_ler(self, mac):
        """Configuração IPv4 atual do adaptador: {nome, dhcp, ip, prefixo, gateway, dns, dns_estatico}."""
        script = self._adaptador(mac) + r'''
$ipif = Get-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4
$ips = @(Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue |
  Where-Object { $_.AddressState -eq 'Preferred' -or $_.AddressState -eq 'Tentative' })
$gw = @(Get-NetRoute -InterfaceIndex $i -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
  Select-Object -ExpandProperty NextHop)
$dns = Get-DnsClientServerAddress -InterfaceIndex $i -AddressFamily IPv4
$chave = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($a.InterfaceGuid)"
$ns = (Get-ItemProperty $chave -Name NameServer -ErrorAction SilentlyContinue).NameServer
@{ nome = $a.Name; dhcp = ($ipif.Dhcp -eq 'Enabled'); ip = $(if ($ips) { $ips[0].IPAddress } else { $null });
   prefixo = $(if ($ips) { [int]$ips[0].PrefixLength } else { $null });
   gateway = $(if ($gw) { $gw[0] } else { $null });
   dns = @($dns.ServerAddresses); dns_estatico = [bool]$ns } | ConvertTo-Json -Compress
'''
        try:
            dados = json.loads(self._ps(script, 60))
        except ValueError:
            raise ErroExecucao('Não consegui ler a configuração de rede.') from None
        return dados

    def rede_conflito(self, ip, mac_proprio):
        """Alguém já responde nesse IP? (ping e tabela ARP). -> texto do conflito ou None."""
        alvo = _ip(ip)
        script = (f"$p = Test-Connection -ComputerName '{alvo}' -Count 2 -Quiet -ErrorAction SilentlyContinue\n"
                  f"$n = Get-NetNeighbor -IPAddress '{alvo}' -ErrorAction SilentlyContinue | Where-Object {{ "
                  "$_.State -in 'Reachable','Stale','Delay','Probe','Permanent' -and $_.LinkLayerAddress -and "
                  "$_.LinkLayerAddress -ne '00-00-00-00-00-00' } | Select-Object -First 1\n"
                  "@{ ping = [bool]$p; arp = $(if ($n) { $n.LinkLayerAddress } else { $null }) } | ConvertTo-Json -Compress")
        try:
            r = json.loads(self._ps(script, 60))
        except ValueError:
            raise ErroExecucao('Não consegui testar conflito de IP.') from None
        arp = (r.get('arp') or '').upper()
        if arp and arp != _mac(mac_proprio):
            return f'{alvo} já está em uso pelo equipamento de MAC {arp}.'
        if r.get('ping') and arp != _mac(mac_proprio):
            return f'{alvo} já responde na rede (ping).'
        return None

    def rede_aplicar(self, mac, cfg):
        """cfg: {'dhcp': True, 'dns': [...] (só se dns_estatico)} ou {'dhcp': False, ip, prefixo, gateway, dns}."""
        script = self._adaptador(mac) + ("Get-NetRoute -InterfaceIndex $i -DestinationPrefix '0.0.0.0/0' -ErrorAction "
                                         'SilentlyContinue | Remove-NetRoute -Confirm:$false\n')
        dns = [_ip(d) for d in (cfg.get('dns') or ())][:2]
        lista_dns = ', '.join(f"'{d}'" for d in dns)
        if cfg.get('dhcp'):
            script += ('Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue | '
                       "Where-Object { $_.PrefixOrigin -eq 'Manual' } | Remove-NetIPAddress -Confirm:$false\n"
                       'Set-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4 -Dhcp Enabled\n')
            script += (f'Set-DnsClientServerAddress -InterfaceIndex $i -ServerAddresses @({lista_dns})\n'
                       if cfg.get('dns_estatico') and dns else
                       'Set-DnsClientServerAddress -InterfaceIndex $i -ResetServerAddresses\n')
        else:
            prefixo = int(cfg['prefixo'])
            if not 1 <= prefixo <= 32:
                raise ErroExecucao('Configuração de rede incompleta.')
            gw = f" -DefaultGateway '{_ip(cfg['gateway'])}'" if cfg.get('gateway') else ''  # a volta pode não ter
            script += ('Set-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4 -Dhcp Disabled\n'
                       'Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue | '
                       'Remove-NetIPAddress -Confirm:$false\n'
                       f"New-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -IPAddress '{_ip(cfg['ip'])}' "
                       f'-PrefixLength {prefixo}{gw} | Out-Null\n')
            script += (f'Set-DnsClientServerAddress -InterfaceIndex $i -ServerAddresses @({lista_dns})\n' if dns
                       else 'Set-DnsClientServerAddress -InterfaceIndex $i -ResetServerAddresses\n')
        return self._ps(script + "'ok'", 90)

    # ------------------------------------------------------------ desinstalar

    def desinstalar_preparar(self, pasta_programa):
        """Copia o desinstalar.ps1 para uma pasta temporária (ele apaga a pasta do programa) e CRIA a tarefa agendada
        como SYSTEM, fora do serviço (o serviço para no meio da desinstalação). Rodar: desinstalar_iniciar."""
        origem = os.path.join(pasta_programa, 'desinstalar.ps1')
        if not os.path.isfile(origem):
            raise ErroExecucao('desinstalar.ps1 não encontrado na pasta do programa.')
        pasta = tempfile.mkdtemp(prefix='agente-ti-desinstalar-')
        destino = os.path.join(pasta, 'desinstalar.ps1')
        shutil.copyfile(origem, destino)
        comando = (f'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "& \'{destino}\' -ApagarDados; '
                   f'schtasks.exe /Delete /F /TN {TAREFA_DESINSTALAR}"')
        cod, saida = self._rodar(['schtasks.exe', '/Create', '/F', '/TN', TAREFA_DESINSTALAR, '/RU', 'SYSTEM', '/SC',
                                  'ONCE', '/ST', '00:00', '/TR', comando], 30)
        if cod != 0:
            raise ErroExecucao(saida[-600:] or 'Não consegui agendar a desinstalação.')
        return 'Desinstalação agendada.'

    def desinstalar_iniciar(self):
        cod, saida = self._rodar(['schtasks.exe', '/Run', '/TN', TAREFA_DESINSTALAR], 30)
        if cod != 0:
            raise ErroExecucao(saida[-600:] or 'Não consegui iniciar a desinstalação.')
        return 'Desinstalação iniciada (tarefa agendada como SYSTEM).'
