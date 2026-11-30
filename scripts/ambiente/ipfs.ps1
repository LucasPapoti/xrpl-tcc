# ipfs.ps1 - controla o no IPFS (kubo) do Pistis (tarefa N02).
#
# Uso:
#   powershell -ExecutionPolicy Bypass -File scripts\ambiente\ipfs.ps1 start-offline
#   powershell -ExecutionPolicy Bypass -File scripts\ambiente\ipfs.ps1 status
#   powershell -ExecutionPolicy Bypass -File scripts\ambiente\ipfs.ps1 stop
#   powershell -ExecutionPolicy Bypass -File scripts\ambiente\ipfs.ps1 start-online -ConfirmPublic
#
# Repositorio isolado: IPFS_PATH=C:\Poli\TCC\redes\nos\ipfs\repo (nao usa ~/.ipfs).
# API em 127.0.0.1:5001, gateway em 127.0.0.1:8081, swarm so em loopback (127.0.0.1:4001).
# O config do repo esta endurecido para offline: Bootstrap [], AutoConf desligado,
# Routing.Type none, sem roteadores delegados, sem resolvers DNS, MDNS/NAT/AutoTLS/Provide
# desligados, Gateway.NoFetch true.
#
# Identidade: todo comando confere se o no que responde em 127.0.0.1:5001 tem o mesmo
# PeerID do repo (Identity.PeerID lido do config; a PrivKey nunca e lida para a saida).
# Se outro no IPFS (ex.: IPFS Desktop com ~/.ipfs) ocupar a porta, o script aborta (exit 4)
# em vez de dizer "ja esta rodando", mostrar o status ou desligar o no errado.
#
# start-online NAO foi autorizado nesta rodada (N00: "IPFS so offline"). Quando for, o uso
# online sera com REPO E IDENTIDADE SEPARADOS (C:\Poli\TCC\redes\nos\ipfs\repo-online, perfil
# padrao), e nao revertendo o endurecimento deste repo, para nao expor na rede publica o PeerID
# usado nos testes offline. Por isso start-online exige -ConfirmPublic E a existencia do
# repo-online (que nao existe hoje); sem ele, recusa com exit 2.
# Nao versionar os repos: eles contem a identidade (PrivKey) do no.
#
# Codigos de saida: 0 ok; 1 falha ao subir/parar; 2 start-online recusado;
# 3 daemon parado (status); 4 a API em 5001 pertence a outro no.

param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('start-offline', 'start-online', 'stop', 'status')]
    [string]$Cmd,
    [switch]$ConfirmPublic
)

$ErrorActionPreference = 'Stop'
$Base       = if ($env:PISTIS_IPFS_BASE) { $env:PISTIS_IPFS_BASE } else { 'C:\Poli\TCC\redes\nos\ipfs' }
$Ipfs       = Join-Path $Base 'bin\ipfs.exe'
$LogDir     = Join-Path $Base 'logs'
$PidFile    = Join-Path $Base 'daemon.pid'
$RepoOff    = Join-Path $Base 'repo'
$RepoOnline = Join-Path $Base 'repo-online'
$ApiUrl     = 'http://127.0.0.1:5001/api/v0'
$ApiPort    = 5001
# O kubo devolve 403 para User-Agent de navegador (o padrao do PS 5.1 comeca com Mozilla).
$UA         = 'pistis-ipfs-ps1'
$env:IPFS_PATH = $RepoOff

function Get-RepoPeerId([string]$Repo) {
    # Le so Identity.PeerID do config; nada do config e impresso.
    $cfg = Join-Path $Repo 'config'
    if (-not (Test-Path $cfg)) { return $null }
    return ((Get-Content -Raw -Path $cfg | ConvertFrom-Json).Identity.PeerID)
}

function Get-ApiId {
    # PeerID do no que responde em 127.0.0.1:5001, ou $null se nada responde.
    try {
        return (Invoke-RestMethod -Method Post -UserAgent $UA -Uri "$ApiUrl/id" -TimeoutSec 3).ID
    } catch { return $null }
}

function Get-ApiOwnerPid {
    $c = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $ApiPort -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($c) { return [int]$c.OwningProcess } else { return $null }
}

# Estado da API: 'down' (nada responde), 'ours' (PeerID do repo) ou 'foreign' (outro no).
function Test-Api {
    $id = Get-ApiId
    if (-not $id) { return 'down' }
    if ($id -eq $script:ExpectedId) { return 'ours' }
    return 'foreign'
}

function Exit-Foreign {
    $id = Get-ApiId
    Write-Output ("ERRO: a API em 127.0.0.1:{0} responde com PeerID {1}, diferente do repo {2} ({3})." -f `
        $ApiPort, $id, $env:IPFS_PATH, $script:ExpectedId)
    Write-Output ("Outro no IPFS esta usando a porta (PID {0}). Nada foi feito." -f (Get-ApiOwnerPid))
    exit 4
}

function Start-Daemon([string[]]$DaemonArgs, [string]$Tag) {
    switch (Test-Api) {
        'ours'    { Write-Output ("Daemon ja esta rodando (PeerID {0}, PID {1})." -f $script:ExpectedId, (Get-ApiOwnerPid)); return }
        'foreign' { Exit-Foreign }
    }
    New-Item -ItemType Directory -Force $LogDir | Out-Null
    $ts  = Get-Date -Format 'yyyyMMdd-HHmmss'
    $out = Join-Path $LogDir "daemon-$Tag-$ts.out.log"
    $err = Join-Path $LogDir "daemon-$Tag-$ts.err.log"
    $p = Start-Process -FilePath $Ipfs -ArgumentList $DaemonArgs -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $out -RedirectStandardError $err
    Set-Content -Path $PidFile -Value $p.Id -Encoding ascii
    for ($i = 0; $i -lt 60; $i++) {
        $st = Test-Api
        if ($st -eq 'ours') { Write-Output "Daemon ($Tag) no ar. PID $($p.Id). PeerID $($script:ExpectedId). Log: $out"; return }
        if ($st -eq 'foreign') { break }
        if ($p.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }
    # Falhou: nao deixar processo orfao nem PID apontando para ele.
    if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Output "Falha ao subir o daemon (processo $($p.Id) encerrado, daemon.pid removido). Ver $out e $err"
    exit 1
}

if ($Cmd -eq 'start-online') {
    if (-not $ConfirmPublic) {
        Write-Output 'start-online liga o no a rede IPFS publica (CIDs ficam resolviveis por terceiros).'
        Write-Output 'Nao autorizado nesta rodada. Para rodar mesmo assim: ipfs.ps1 start-online -ConfirmPublic'
        exit 2
    }
    if (-not (Test-Path (Join-Path $RepoOnline 'config'))) {
        Write-Output "start-online usa um repo e uma identidade separados: $RepoOnline (nao existe)."
        Write-Output 'Crie-o com IPFS_PATH apontando para ele e "ipfs init" (perfil padrao) quando o uso online for autorizado.'
        Write-Output 'O repo offline (endurecido) nao e reaproveitado online.'
        exit 2
    }
    $env:IPFS_PATH = $RepoOnline
}

$script:ExpectedId = Get-RepoPeerId $env:IPFS_PATH
if (-not $script:ExpectedId) { Write-Output "ERRO: nao achei Identity.PeerID em $env:IPFS_PATH\config."; exit 1 }

switch ($Cmd) {
    'start-offline' {
        Start-Daemon @('daemon', '--offline') 'offline'
    }
    'start-online' {
        Write-Output "AVISO: modo online com o repo $RepoOnline. So documentos cifrados e ficticios."
        Start-Daemon @('daemon') 'online'
    }
    'stop' {
        $st = Test-Api
        if ($st -eq 'foreign') { Exit-Foreign }
        if ($st -eq 'ours') {
            # shutdown pela API so depois de conferir o PeerID (nao pelo arquivo repo\api).
            try { $null = Invoke-RestMethod -Method Post -UserAgent $UA -Uri "$ApiUrl/shutdown" -TimeoutSec 5 } catch { }
            for ($i = 0; $i -lt 20 -and ((Test-Api) -eq 'ours'); $i++) { Start-Sleep -Milliseconds 500 }
        }
        if (Test-Path $PidFile) {
            $procId = [int](Get-Content $PidFile)
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($proc -and $proc.ProcessName -eq 'ipfs') { Stop-Process -Id $procId -Force }
            Remove-Item $PidFile -Force
        }
        if ((Test-Api) -eq 'ours') { Write-Output 'Daemon ainda responde.'; exit 1 } else { Write-Output 'Daemon parado.' }
    }
    'status' {
        $st = Test-Api
        if ($st -eq 'down') { Write-Output 'Daemon parado (API nao responde em 127.0.0.1:5001).'; exit 3 }
        if ($st -eq 'foreign') { Exit-Foreign }
        $id = Invoke-RestMethod -Method Post -UserAgent $UA -Uri "$ApiUrl/id"
        Write-Output ("ID: {0}  (confere com Identity.PeerID do repo)" -f $id.ID)
        Write-Output ("AgentVersion: {0}" -f $id.AgentVersion)
        Write-Output ("Addresses: {0}" -f (($id.Addresses) -join ', '))
        try {
            $null = Invoke-RestMethod -Method Post -UserAgent $UA -Uri "$ApiUrl/swarm/peers" -TimeoutSec 3
            Write-Output 'Modo: ONLINE (swarm/peers respondeu)'
        } catch {
            Write-Output 'Modo: OFFLINE (swarm/peers recusado pelo daemon)'
        }
        Write-Output '--- ipfs repo stat'
        & $Ipfs repo stat
        $apiPid = Get-ApiOwnerPid
        $filePid = $null
        if (Test-Path $PidFile) { $filePid = [int](Get-Content $PidFile) }
        if ($filePid -and $filePid -ne $apiPid) {
            Write-Output ("AVISO: daemon.pid = {0}, mas a porta 5001 e do PID {1}." -f $filePid, $apiPid)
        }
        Write-Output ("--- sockets do processo do daemon (PID {0})" -f $apiPid)
        $tcp = @(Get-NetTCPConnection -OwningProcess $apiPid -ErrorAction SilentlyContinue)
        $udp = @(Get-NetUDPEndpoint -OwningProcess $apiPid -ErrorAction SilentlyContinue)
        $listen = @($tcp | Where-Object { $_.State -eq 'Listen' })
        $other  = @($tcp | Where-Object { $_.State -ne 'Listen' })
        $loop   = @('127.0.0.1', '::1')
        $remote = @($other | Where-Object { $loop -notcontains $_.RemoteAddress })
        $listen | ForEach-Object { 'TCP Listen  {0}:{1}' -f $_.LocalAddress, $_.LocalPort }
        $other  | ForEach-Object { 'TCP {0}  {1}:{2} -> {3}:{4}' -f $_.State, $_.LocalAddress, $_.LocalPort, $_.RemoteAddress, $_.RemotePort }
        $udp    | ForEach-Object { 'UDP         {0}:{1}' -f $_.LocalAddress, $_.LocalPort }
        $extListen = @($listen | Where-Object { $loop -notcontains $_.LocalAddress })
        Write-Output ("Resumo: {0} em escuta ({1} fora de loopback), {2} outras TCP, {3} conexoes remotas, {4} sockets UDP." -f `
            $listen.Count, $extListen.Count, $other.Count, $remote.Count, $udp.Count)
    }
}
