<#
.SYNOPSIS
  Gera o pacote do agente: dist\agente-<versão>.zip (PyInstaller --onedir + instalador + WinSW). Depois, assinar:
      python agente\scripts\assinar_versao.py agente\dist\agente-<versão>.zip

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File agente\build.ps1 -WinSW C:\caminho\WinSW-x64.exe
  (o mesmo WinSW usado nos serviços do servidor)

.NOTES
  A versão vem de agente_ti\__init__.py (VERSAO): aumente antes de gerar uma versão nova.
  A chave pública de publicação (chave_publicacao.pub) é embutida no executável. Sem ela o agente nunca se atualiza.
  -SemWinSW gera um pacote só de TESTE (roda com --console; o instalar.ps1 recusa).
#>
[CmdletBinding()]
param([string]$WinSW = 'C:\Servicos\bin\WinSW-x64.exe', [string]$Python = 'python', [switch]$SemWinSW)
$ErrorActionPreference = 'Stop'
$aqui = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $aqui
if (-not $SemWinSW -and -not (Test-Path $WinSW)) { throw "WinSW não encontrado em $WinSW (copie o do servidor: C:\Servicos\bin\WinSW-x64.exe)." }

$versao = (& $Python -c "import agente_ti; print(agente_ti.VERSAO)").Trim()
$pub = ''
if (Test-Path 'chave_publicacao.pub') { $pub = (Get-Content 'chave_publicacao.pub' -Raw).Trim() }
if (-not $pub) { Write-Warning 'Sem chave_publicacao.pub: este pacote NUNCA vai se atualizar sozinho (gere com scripts\gerar_chave_publicacao.py).' }
$modulo = "`"`"`"Gerado pelo build.ps1 a partir de chave_publicacao.pub.`"`"`"`nPUBLICACAO = '$pub'`n"
$arquivoChave = Join-Path $aqui 'agente_ti\chave_publicacao.py'
$original = [IO.File]::ReadAllText($arquivoChave)
try {
    [IO.File]::WriteAllText($arquivoChave, $modulo, (New-Object Text.UTF8Encoding($false)))
    & $Python -m PyInstaller --noconfirm --clean --onedir --console --name AgenteTI `
        --distpath build\dist --workpath build\work --specpath build AgenteTI.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller falhou.' }
} finally {
    [IO.File]::WriteAllText($arquivoChave, $original, (New-Object Text.UTF8Encoding($false)))
}
$pacote = Join-Path $aqui 'build\dist\AgenteTI'
Set-Content -Path (Join-Path $pacote 'versao.txt') -Value $versao -Encoding ASCII
Copy-Item 'instalar.ps1', 'desinstalar.ps1', 'AgenteTI-servico.xml' -Destination $pacote -Force
if ($SemWinSW) { Write-Warning 'Pacote de TESTE sem WinSW.' }
else { Copy-Item $WinSW -Destination (Join-Path $pacote 'AgenteTI-servico.exe') -Force }
New-Item -ItemType Directory -Force -Path 'dist' | Out-Null
$zip = Join-Path $aqui "dist\agente-$versao.zip"
# zip pelo Python: o Compress-Archive do PowerShell 5.1 grava caminhos com "\"
& $Python -c "import shutil,sys; shutil.make_archive(sys.argv[1][:-4], 'zip', sys.argv[2])" $zip $pacote
if ($LASTEXITCODE -ne 0) { throw 'Não consegui gerar o zip.' }
Write-Host "Pacote: $zip"
Write-Host "Agora assine: $Python agente\scripts\assinar_versao.py agente\dist\agente-$versao.zip"
