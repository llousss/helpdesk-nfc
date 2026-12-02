<#
.SYNOPSIS
  Remove o Agente TI desta máquina (rodar como ADMINISTRADOR).

.EXAMPLE
  & 'C:\Program Files\AgenteTI\desinstalar.ps1'              # remove o programa, mantém a identidade (reinstalar volta igual)
  & 'C:\Program Files\AgenteTI\desinstalar.ps1' -ApagarDados # também apaga chave, id e logs (revogue na área do TI)
#>
[CmdletBinding()]
param([switch]$ApagarDados)
$ErrorActionPreference = 'Continue'
$id = 'AgenteTI'
$programa = Join-Path $env:ProgramFiles $id
$dados = Join-Path $env:ProgramData $id
$adm = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $adm) { Write-Host 'Rode como administrador.' -ForegroundColor Red; exit 1 }

$servicoExe = Join-Path $programa 'AgenteTI-servico.exe'
if (Get-Service -Name $id -ErrorAction SilentlyContinue) {
    & $servicoExe stop | Out-Null
    Start-Sleep -Seconds 3
    & $servicoExe uninstall | Out-Null
}
& schtasks.exe /Delete /F /TN 'AgenteTI-Vigia' 2>$null | Out-Null
$atual = Join-Path $programa 'atual'
if (Test-Path $atual) { cmd /c rmdir "$atual" | Out-Null }   # tira só a junção
Set-Location $env:TEMP
Remove-Item -Recurse -Force $programa -ErrorAction SilentlyContinue
if ($ApagarDados) {
    Remove-Item -Recurse -Force $dados -ErrorAction SilentlyContinue
    Write-Host 'Agente removido, com chave e dados. Revogue a máquina na área do TI (Dispositivos > máquina > Revogar).'
} else {
    Write-Host "Agente removido. A identidade da máquina ficou em $dados (reinstalar volta com o mesmo id)."
}
