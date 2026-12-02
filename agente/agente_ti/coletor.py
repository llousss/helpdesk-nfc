"""O que o agente lê da máquina. SÓ o necessário para o suporte (texto completo em docs/agente.md):
hardware, Windows e atualizações, antivírus, rede, discos, impressoras, programas instalados, uptime, eventos
críticos resumidos e (se o TI ligar) o usuário logado. Nunca arquivos do usuário, navegação, telas ou teclado.

- `vida()`: leve, a cada minuto, só com chamadas do Windows via ctypes (sem abrir processo);
- `inventario()`: completo, a cada N minutos, num único PowerShell (CIM/registro) que devolve JSON.
"""
import base64
import ctypes
import json
import socket
import subprocess
import sys
from ctypes import wintypes

SCRIPT_INVENTARIO = r'''
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Iso($d) { if ($d) { ([datetime]$d).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') } else { $null } }
$cs = Get-CimInstance Win32_ComputerSystem
$bios = Get-CimInstance Win32_BIOS
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$cv = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$discos = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object {
  @{ letra = $_.DeviceID; rotulo = $_.VolumeName; sistema_arquivos = $_.FileSystem; total = [int64]$_.Size; livre = [int64]$_.FreeSpace } })
$fisicos = @(Get-PhysicalDisk | ForEach-Object {
  @{ modelo = $_.FriendlyName; tipo = [string]$_.MediaType; tamanho = [int64]$_.Size; saude = [string]$_.HealthStatus;
     status = [string]($_.OperationalStatus -join ',') } })
$hot = @(Get-HotFix | Where-Object { $_.InstalledOn } | Sort-Object InstalledOn -Descending | Select-Object -First 15 | ForEach-Object {
  @{ id = $_.HotFixID; descricao = $_.Description; instalada_em = (Iso $_.InstalledOn) } })
$mp = Get-MpComputerStatus
$defender = $null
if ($mp) { $defender = @{ ativo = [bool]$mp.AntivirusEnabled; tempo_real = [bool]$mp.RealTimeProtectionEnabled;
  definicoes_em = (Iso $mp.AntivirusSignatureLastUpdated); versao_definicoes = [string]$mp.AntivirusSignatureVersion } }
$produtos = @(Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | ForEach-Object {
  $s = [int]$_.productState
  @{ nome = $_.displayName; ativo = ((($s -shr 8) -band 0x10) -ne 0); atualizado = (($s -band 0xFF) -eq 0) } })
$fisicas = @(Get-NetAdapter -Physical)
$rede = @(Get-CimInstance Win32_NetworkAdapterConfiguration -Filter 'IPEnabled=True' | ForEach-Object {
  $idx = $_.InterfaceIndex; $na = $fisicas | Where-Object { $_.InterfaceIndex -eq $idx } | Select-Object -First 1
  $tipo = 'outro'
  if ($na) { if ($na.NdisPhysicalMedium -eq 9 -or $na.InterfaceDescription -match 'Wi-?Fi|Wireless|802\.11') { $tipo = 'wifi' } else { $tipo = 'cabo' } }
  @{ nome = $(if ($na) { $na.Name } else { $_.Description }); descricao = $_.Description; mac = $_.MACAddress;
     ips = @($_.IPAddress); mascaras = @($_.IPSubnet); gateway = @($_.DefaultIPGateway); dns = @($_.DNSServerSearchOrder);
     dhcp = [bool]$_.DHCPEnabled; tipo = $tipo; velocidade = $(if ($na) { [int64]$na.Speed } else { $null }) } })
$estados = @{ 1 = 'outro'; 2 = 'desconhecido'; 3 = 'pronta'; 4 = 'imprimindo'; 5 = 'aquecendo'; 6 = 'parada'; 7 = 'offline' }
$trabalhos = @(Get-CimInstance Win32_PrintJob)
$impressoras = @(Get-CimInstance Win32_Printer | ForEach-Object {
  $n = $_.Name
  @{ nome = $n; driver = $_.DriverName; porta = $_.PortName; padrao = [bool]$_.Default; rede = [bool]$_.Network;
     fila = @($trabalhos | Where-Object { $_.Name -like "$n,*" }).Count; status = $estados[[int]$_.PrinterStatus] } })
$chaves = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
$software = @(Get-ItemProperty $chaves | Where-Object { $_.DisplayName -and -not $_.SystemComponent -and -not $_.ParentKeyName } |
  Sort-Object DisplayName -Unique | ForEach-Object { @{ nome = $_.DisplayName; versao = $_.DisplayVersion; editor = $_.Publisher } })
$ev = Get-WinEvent -FilterHashtable @{ LogName = 'System', 'Application'; Level = 1, 2; StartTime = (Get-Date).AddHours(-24) } -MaxEvents 500
$eventos = @($ev | Group-Object LogName, ProviderName, Id | Sort-Object Count -Descending | Select-Object -First 25 | ForEach-Object {
  $u = $_.Group | Sort-Object TimeCreated -Descending | Select-Object -First 1
  $m = ''; try { $m = (($u.Message -split "`n")[0]).Trim() } catch { }
  @{ log = $u.LogName; fonte = $u.ProviderName; id = $u.Id; nivel = $(if ($u.Level -eq 1) { 'critico' } else { 'erro' });
     quantidade = $_.Count; ultimo_em = (Iso $u.TimeCreated); mensagem = $m } })
$build = [string]$cv.CurrentBuild; if ($cv.UBR) { $build = "$build.$($cv.UBR)" }
@{
  hostname = $env:COMPUTERNAME; usuario = $cs.UserName; fabricante = $cs.Manufacturer; modelo = $cs.Model; serie = $bios.SerialNumber
  cpu = @{ nome = $cpu.Name; nucleos = $cpu.NumberOfCores; threads = $cpu.NumberOfLogicalProcessors }
  ram_bytes = [int64]$cs.TotalPhysicalMemory; discos = $discos; discos_fisicos = $fisicos
  so = @{ nome = $os.Caption; versao = $os.Version; build = $build; exibicao = $cv.DisplayVersion; arquitetura = $os.OSArchitecture;
          instalado_em = (Iso $os.InstallDate) }
  atualizacoes = $hot; antivirus = @{ produtos = $produtos; defender = $defender }; rede = $rede
  uptime_s = [int64]((Get-Date) - $os.LastBootUpTime).TotalSeconds; impressoras = $impressoras; software = $software; eventos = $eventos
} | ConvertTo-Json -Depth 6 -Compress
'''


class ErroColeta(Exception):
    pass


def inventario(coletar_usuario=False, executar=subprocess.run, timeout=240):
    """Roda o PowerShell de inventário. -> dict (o servidor valida de novo; aqui só tira o que não deve sair)."""
    codificado = base64.b64encode(SCRIPT_INVENTARIO.encode('utf-16-le')).decode('ascii')
    flags = 0x08000000 if sys.platform == 'win32' else 0  # CREATE_NO_WINDOW
    try:
        r = executar(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                      '-EncodedCommand', codificado], capture_output=True, timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ErroColeta(f'PowerShell não rodou: {e}') from None
    saida = (r.stdout or b'').decode('utf-8', errors='replace').lstrip('﻿').strip()
    try:
        dados = json.loads(saida)
    except ValueError:
        raise ErroColeta(f'PowerShell não devolveu JSON (código {r.returncode}): {saida[:200]!r}') from None
    if not isinstance(dados, dict):
        raise ErroColeta('PowerShell devolveu um formato inesperado.')
    if not coletar_usuario:
        dados['usuario'] = None
    return dados


# ---------------------------------------------------------------- vida (ctypes, sem processo)

class _MemoriaEx(ctypes.Structure):
    _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD), ('ullTotalPhys', ctypes.c_uint64),
                ('ullAvailPhys', ctypes.c_uint64), ('ullTotalPageFile', ctypes.c_uint64),
                ('ullAvailPageFile', ctypes.c_uint64), ('ullTotalVirtual', ctypes.c_uint64),
                ('ullAvailVirtual', ctypes.c_uint64), ('ullAvailExtendedVirtual', ctypes.c_uint64)]


def _discos_fixos(k32):
    saida = []
    mascara = k32.GetLogicalDrives()
    for i in range(26):
        if not mascara & (1 << i):
            continue
        raiz = f'{chr(65 + i)}:\\'
        if k32.GetDriveTypeW(raiz) != 3:  # DRIVE_FIXED
            continue
        livre, total, _ = ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
        if k32.GetDiskFreeSpaceExW(raiz, ctypes.byref(livre), ctypes.byref(total), ctypes.byref(_)):
            saida.append({'letra': raiz[:2], 'total': total.value, 'livre': livre.value})
    return saida


def ips_locais():
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({i[4][0] for i in infos if not i[4][0].startswith('127.')})


def vida():
    if sys.platform != 'win32':  # pragma: no cover
        return {'uptime_s': None, 'ram_total': None, 'ram_livre': None, 'discos': [], 'ips': ips_locais()}
    k32 = ctypes.windll.kernel32
    k32.GetTickCount64.restype = ctypes.c_uint64
    mem = _MemoriaEx()
    mem.dwLength = ctypes.sizeof(_MemoriaEx)
    k32.GlobalMemoryStatusEx(ctypes.byref(mem))
    return {'uptime_s': int(k32.GetTickCount64() // 1000), 'ram_total': mem.ullTotalPhys, 'ram_livre': mem.ullAvailPhys,
            'discos': _discos_fixos(k32), 'ips': ips_locais()}
