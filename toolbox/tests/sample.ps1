<# block comment with Fake-Call #>
param([string]$Name = "world", [switch]$Force)

function Write-Log {
    param([string]$Msg)
    Write-Host "[log] $Msg"          # trailing comment Hidden-Call
}

function Get-Greeting($who) {
    Write-Log "greeting $who"
    return "Hello, $($who.ToUpper())"
}

function Invoke-Build {
    git status --short
    if (Test-Path .\build) {
        Remove-Item -Recurse .\build
    } elseif ($Force) {
        Write-Log "forced"
    } else {
        New-Item -ItemType Directory build | Out-Null
    }
    foreach ($f in Get-ChildItem *.c) {
        & gcc -c $f.Name
    }
    Get-Content log.txt | ForEach-Object { Write-Log $_ } | Out-Null
    switch ($Name) {
        'a' { Get-Date }
        default { Get-Random }
    }
    try { Start-Process -FilePath notepad.exe -ArgumentList "x.txt" } catch { Write-Log "failed" }
    $ok = (Test-Path x) -and (Get-Item x)
    [System.IO.File]::ReadAllText("x")
    return
    Write-Log "never"
}

Write-Log (Get-Greeting $Name)
Invoke-Build
cmd /c dir
Invoke-Expression "ping localhost"
.\other.ps1 -Flag 1
exit 0
Write-Log "after exit"
