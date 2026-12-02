<#
.SYNOPSIS
  Instala (ou reinstala) o Agente TI nesta máquina como serviço do Windows. Rodar como ADMINISTRADOR,
  dentro da pasta do pacote extraído (agente-X.Y.Z.zip).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\instalar.ps1 -Servidor http://198.51.100.10 -ChaveServidor <base64> -Codigo ABCD-EFGH-JKLM

  O comando pronto (com servidor, chave e código) aparece na área do TI: Administração > Agente > Gerar código.

.NOTES
  - Programa em C:\Program Files\AgenteTI (versoes\<versão>, junção "atual" e o serviço WinSW).
  - Dados em C:\ProgramData\AgenteTI, só para SYSTEM e Administradores (chave da máquina protegida pela DPAPI).
  - Reinstalar mantém a identidade da máquina (chave e id). -Reregistrar apaga a identidade e registra de novo.
  - Instalação em várias máquinas: mesmo comando com um código de LOTE (ex.: script de logon/tarefa do Google
    Workspace ou execução remota); docs/agente.md.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Servidor,
    [Parameter(Mandatory = $true)][string]$ChaveServidor,
    [string]$Codigo = '',
    [switch]$Reregistrar
)
$ErrorActionPreference = 'Stop'
$id = 'AgenteTI'
$aqui = Split-Path -Parent $MyInvocation.MyCommand.Path
$programa = Join-Path $env:ProgramFiles $id
$dados = Join-Path $env:ProgramData $id

function Falhar($msg) { Write-Host "ERRO: $msg" -ForegroundColor Red; exit 1 }

# --- conferências
$adm = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $adm) { Falhar 'Rode como administrador (botão direito no PowerShell > Executar como administrador).' }
if ($Servidor -notmatch '^https?://[^/\s]+$') { Falhar "Servidor inválido: '$Servidor' (ex.: http://198.51.100.10, sem barra no fim)." }
try { $bruto = [Convert]::FromBase64String($ChaveServidor.Trim()) } catch { $bruto = $null }
if (-not $bruto -or $bruto.Length -ne 32) { Falhar 'ChaveServidor inválida: copie a chave pública mostrada na área do TI.' }
foreach ($f in @('AgenteTI.exe', 'versao.txt', 'AgenteTI-servico.exe', 'AgenteTI-servico.xml')) {
    if (-not (Test-Path (Join-Path $aqui $f))) { Falhar "Falta $f na pasta do pacote. Extraia o zip inteiro." }
}
$versao = (Get-Content (Join-Path $aqui 'versao.txt') -Raw).Trim()
$sha = [Security.Cryptography.SHA256]::Create().ComputeHash($bruto)
$hex = -join ($sha[0..7] | ForEach-Object { $_.ToString('X2') })
$digital = ($hex -split '(.{4})' | Where-Object { $_ }) -join ' '
Write-Host "Agente TI $versao -> $Servidor"
Write-Host "Impressão digital da chave do servidor: $digital  (confira com a área do TI)" -ForegroundColor Cyan

# --- para o serviço antigo, se houver
$servicoExe = Join-Path $programa 'AgenteTI-servico.exe'
if (Get-Service -Name $id -ErrorAction SilentlyContinue) {
    Write-Host 'Parando o agente instalado...'
    & $servicoExe stop | Out-Null
    Start-Sleep -Seconds 3
}

# --- programa: versoes\<versão> + junção atual + WinSW
$pastaVersao = Join-Path $programa "versoes\$versao"
New-Item -ItemType Directory -Force -Path $pastaVersao | Out-Null
Get-ChildItem -Path $aqui -Exclude 'AgenteTI-servico.exe', 'AgenteTI-servico.xml', 'instalar.ps1', 'desinstalar.ps1' |
    Copy-Item -Destination $pastaVersao -Recurse -Force
Copy-Item (Join-Path $aqui 'AgenteTI-servico.exe'), (Join-Path $aqui 'AgenteTI-servico.xml'), (Join-Path $aqui 'desinstalar.ps1') -Destination $programa -Force
$atual = Join-Path $programa 'atual'
if (Test-Path $atual) { cmd /c rmdir "$atual" | Out-Null }
cmd /c mklink /J "$atual" "$pastaVersao" | Out-Null
if (-not (Test-Path (Join-Path $atual 'AgenteTI.exe'))) { Falhar 'Não consegui criar a junção "atual".' }

# --- dados: pasta só para SYSTEM (S-1-5-18) e Administradores (S-1-5-32-544)
New-Item -ItemType Directory -Force -Path (Join-Path $dados 'logs') | Out-Null
# dono = Administradores (uma pasta criada antes por outro usuário continuaria dele e ele poderia reabrir a ACL)
& icacls $dados /setowner '*S-1-5-32-544' /T /C /Q | Out-Null
& icacls $dados /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' /T /Q | Out-Null
if ($Reregistrar) {
    Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $dados 'chave.dpapi'), (Join-Path $dados 'estado.json')
}
$registrado = Test-Path (Join-Path $dados 'estado.json')
if (-not $registrado -and -not $Codigo) { Falhar 'Primeira instalação: informe -Codigo (gerado na área do TI).' }
$cfg = [ordered]@{ servidor = $Servidor; chave_servidor = $ChaveServidor.Trim() }
if ($Codigo -and -not $registrado) { $cfg.codigo_registro = $Codigo.Trim() }
$json = $cfg | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $dados 'agente.json'), $json, (New-Object Text.UTF8Encoding($false)))

# --- serviço
if (-not (Get-Service -Name $id -ErrorAction SilentlyContinue)) {
    & $servicoExe install | Out-Null
    if ($LASTEXITCODE -ne 0) { Falhar 'WinSW não conseguiu instalar o serviço.' }
}
& $servicoExe start | Out-Null
Write-Host 'Serviço iniciado. Esperando o primeiro contato com o HelpDesk...'
$log = Join-Path $dados 'logs\agente.log'
for ($i = 0; $i -lt 45; $i++) {
    Start-Sleep -Seconds 2
    if ((Test-Path $log) -and (Select-String -Path $log -Pattern 'Registrado no HelpDesk|Agente .* iniciado' -Quiet)) { break }
}
if (Test-Path $log) { Get-Content $log -Tail 5 }
Write-Host ''
Write-Host 'Pronto. A máquina aparece em Dispositivos na área do TI em até 1 minuto.' -ForegroundColor Green
Write-Host "Log: $log   |   Remover: & '$programa\desinstalar.ps1'"
