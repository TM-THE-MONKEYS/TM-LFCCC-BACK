# LFCCC em Windows Home: Ubuntu no WSL2 + Docker. Rodar como Administrador.
# Uso: powershell -ExecutionPolicy Bypass -File .\preparar-host-wsl.ps1
# Pode ser rodado várias vezes; cada passo pula o que já está feito.
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
function Passo($t) { Write-Host "`n==> $t" -ForegroundColor Cyan }

Passo 'Checagens'
$os = Get-CimInstance Win32_OperatingSystem
Write-Host "Windows: $($os.Caption) build $($os.BuildNumber)"
if ([int]$os.BuildNumber -lt 22621) { throw 'Precisa do Windows 11 22H2 ou mais novo (rede espelhada do WSL). Rode o Windows Update e tente de novo.' }
$virt = (Get-CimInstance Win32_Processor | Select-Object -First 1).VirtualizationFirmwareEnabled
$hv   = (Get-CimInstance Win32_ComputerSystem).HypervisorPresent
if (-not $virt -and -not $hv) { throw 'Virtualização desligada na BIOS. Alguém no local precisa ligar.' }
$ramGB = [math]::Round($os.TotalVisibleMemorySize/1MB,1)
Write-Host "RAM total: $ramGB GB"
$WslMem = '4GB'
if ($ramGB -lt 7) { $WslMem = '2GB'; Write-Host 'ATENÇÃO: pouca memória. O WSL vai usar no máximo 2 GB; o PC fica no limite.' -ForegroundColor Yellow }

Passo 'WSL e Ubuntu'
$ErrorActionPreference = 'Continue'
$distros = @(& wsl.exe -l -q 2>&1 | ForEach-Object { "$_" -replace "`0",'' } | Where-Object { $_.Trim() -ne '' } | ForEach-Object { $_.Trim() })
$ErrorActionPreference = 'Stop'
if (-not ($distros -contains $Distro)) {
  $ErrorActionPreference = 'Continue'
  wsl.exe --install -d $Distro --no-launch
  $ErrorActionPreference = 'Stop'
  Write-Host "`nSe o Windows pedir, REINICIE e rode este script de novo." -ForegroundColor Yellow
  Write-Host "Depois do reinício: abra 'Ubuntu 24.04' no menu Iniciar uma vez, crie o usuário e a senha do Linux, feche e rode este script de novo." -ForegroundColor Yellow
  exit 0
}
$ErrorActionPreference = 'Continue'; wsl.exe --update | Out-Null; $ErrorActionPreference = 'Stop'

Passo 'Configuração do WSL (.wslconfig): rede espelhada, sempre ligado'
$cfg = @"
[wsl2]
networkingMode=mirrored
memory=$WslMem
processors=2
vmIdleTimeout=-1
firewall=true
"@
$cfgPath = Join-Path $env:USERPROFILE '.wslconfig'
if (Test-Path $cfgPath) { Copy-Item $cfgPath "$cfgPath.bak" -Force }
Set-Content -Path $cfgPath -Value $cfg -Encoding ascii
wsl.exe --shutdown

Passo 'Firewall: liberar porta 80 só para a rede local'
if (-not (Get-NetFirewallRule -Name 'LFCCC-HTTP' -ErrorAction SilentlyContinue)) {
  New-NetFirewallRule -Name 'LFCCC-HTTP' -DisplayName 'LFCCC HTTP (LAN)' -Direction Inbound -Protocol TCP -LocalPort 80 -RemoteAddress LocalSubnet -Action Allow | Out-Null
}
if (Get-Command New-NetFirewallHyperVRule -ErrorAction SilentlyContinue) {
  if (-not (Get-NetFirewallHyperVRule -Name 'LFCCC-WSL-HTTP' -ErrorAction SilentlyContinue)) {
    New-NetFirewallHyperVRule -Name 'LFCCC-WSL-HTTP' -DisplayName 'LFCCC WSL HTTP' -Direction Inbound `
      -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 80 | Out-Null
  }
}

Passo 'Energia: nunca suspender na tomada; fechar a tampa não faz nada'
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT

Passo 'Tarefa agendada: ligar o Ubuntu (e o sistema) quando alguém entrar no Windows'
# Sem senha da conta: a tarefa roda no login do usuário (PIN serve), em janela oculta.
$user = "$env:USERDOMAIN\$env:USERNAME"
$cmd  = "wsl.exe -d $Distro -u root --exec /bin/sh -c 'while true; do sleep 3600; done'"
$action    = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -Command `"$cmd`""
$trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$set       = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName 'LFCCC-WSL' -Action $action -Trigger $trigger -Principal $principal -Settings $set -Force | Out-Null
Start-ScheduledTask -TaskName 'LFCCC-WSL'
Write-Host "Tarefa LFCCC-WSL criada para $user. Depois de reiniciar, alguém precisa entrar no Windows (PIN) para o sistema subir." -ForegroundColor Yellow

Passo 'Pronto'
Write-Host 'Agora, no PowerShell (sem ser admin):' -ForegroundColor Green
Write-Host '  wsl -d Ubuntu-24.04'
Write-Host '  cp /mnt/c/Users/Publico/lfccc/instalar-lfccc.sh ~ && bash ~/instalar-lfccc.sh   (ajuste o caminho se a pasta for outra)'
