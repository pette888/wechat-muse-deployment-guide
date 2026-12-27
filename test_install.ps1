# Standalone tests. No Pester, external processes, network, prompts, or changes.
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\install.ps1"
$script:Passed = 0

function Assert-MuseCheck([bool]$Condition, [string]$Name) {
    if (!$Condition) { throw "FAILED: $Name" }
    $script:Passed++
}

function Assert-MuseThrows([scriptblock]$Body, [string]$Name) {
    $failed = $false
    try { [void](& $Body) } catch { $failed = $true }
    Assert-MuseCheck $failed $Name
}

function Test-MuseInputs {
    $options = Read-MuseOptions @('--apply','--interactive','--json','--root','E:\路径 含空格',
        '--key','E:\private keys\identity','--server','operator@server.invalid','--port','22')
    Assert-MuseCheck ($options.Count -eq 7) 'full deployment arguments'
    Assert-MuseCheck ((Read-MuseOptions @('--messaging-only','--apply')).Count -eq 2) 'messaging only'
    Assert-MuseCheck ((Read-MuseOptions @('--alpha-exe','E:\应用程序\Alpha.exe')).Count -eq 1) 'specific Alpha'
    Assert-MuseThrows { Read-MuseOptions @('--alpha-exe','E:\fake.exe') } 'wrong Alpha executable'
    Assert-MuseThrows { Read-MuseOptions @('--alpha-exe','E:\Alpha.exe','--messaging-only') } 'contradictory options'
    Assert-MuseThrows { Read-MuseOptions @('--port','22') } 'no server for port'
    Assert-MuseThrows { Read-MuseOptions @('--key','E:\file') } 'no server for key'
    Assert-MuseCheck ((Read-MuseOptions @()).Count -eq 0) 'read-only default'
    Assert-MuseThrows { Read-MuseOptions @('--ap') } 'no abbreviations'
    Assert-MuseThrows { Read-MuseOptions @('--apply','--apply') } 'duplicate'
    Assert-MuseThrows { Read-MuseOptions @('--root') } 'missing value'
    Assert-MuseThrows { Read-MuseOptions @('--token','synthetic') } 'no secrets'
    Assert-MuseThrows { Read-MuseOptions @('--port','0') } 'reserved port'
    Assert-MuseThrows { Read-MuseOptions @('--port','65536') } 'port range'
    Assert-MuseThrows { Read-MuseOptions @('--server','x:fake@server.invalid') } 'password syntax'
    Assert-MuseThrows { Read-MuseOptions @('--root','\\server\share') } 'unc root'
    Assert-MuseThrows { Read-MuseOptions @('--root','E:\dir\..\another') } 'parent path'
    Assert-MuseThrows { Read-MuseOptions @('--key','relative') } 'relative path'
    Assert-MuseThrows { Read-MuseOptions @('--interactive') } 'no read-only prompts'
    Assert-MuseThrows { ConvertTo-MuseArgument 'bad"quote' } 'no quoted injection'
    Assert-MuseCheck ((ConvertTo-MuseArgument 'D:\root dir\') -ceq '"D:\root dir\\"') 'trailing slash'
    $command = New-MuseProcessInfo 'E:\verified\python.exe' @('-I','-B','-X','utf8','E:\test files\deploy.py',
        '--root','E:\text with & ( )') $false
    Assert-MuseCheck (!$command.UseShellExecute -and $command.WorkingDirectory -eq [Environment]::SystemDirectory) 'controlled cwd'
    Assert-MuseCheck ($command.Arguments.EndsWith('"E:\text with & ( )"')) 'literal shell characters'
    Assert-MuseCheck ($command.EnvironmentVariables['PATH'].Split(';')[0] -eq [Environment]::SystemDirectory) 'trusted PATH'
    $cmd = [IO.File]::ReadAllText("$PSScriptRoot\Install.cmd")
    Assert-MuseCheck ($cmd.Contains('--apply --interactive') -and !$cmd.Contains('%*') -and
        $cmd.Contains('DisableDelayedExpansion') -and $cmd.Contains('\WindowsPowerShell\v1.0\powershell.exe')) 'double-click defaults'
}

function Test-MuseArchiveGuards {
    Test-MuseArchiveNames "python/python.exe"
    Assert-MuseThrows { Test-MuseArchiveNames 'python/../other.exe' } 'path traversal'
    Assert-MuseThrows { Test-MuseArchiveNames '/root/python.exe' } 'absolute'
    Assert-MuseThrows { Test-MuseArchiveNames 'python/C:unsafe' } 'alternate stream'
    Assert-MuseThrows { Test-MuseArchiveNames 'python\escape' } 'backslashes'
    Assert-MuseThrows { Test-MuseArchiveNames 'python/other.py' } 'missing interpreter'
    $originalSize = $script:ArchiveSize
    $originalSha = $script:ArchiveSha
    $file = "$PSScriptRoot\Install.cmd"
    try {
        $script:ArchiveSize = [IO.FileInfo]::new($file).Length
        $script:ArchiveSha = Get-MuseHash $file
        Test-MuseArchive $file
        $script:ArchiveSha = '0' * 64
        Assert-MuseThrows { Test-MuseArchive $file } 'hash mismatch'
        $script:ArchiveSize++
        Assert-MuseThrows { Test-MuseArchive $file } 'size mismatch'
    } finally {
        $script:ArchiveSize = $originalSize
        $script:ArchiveSha = $originalSha
    }
    Assert-MuseCheck ($script:ArchiveSha -ceq '7c45c9622400d578709a9b2cddbe8124cc21d382409d9f13406d706d28e31b14' -and
        $script:ArchiveSize -eq 21980728 -and $script:ArchiveUrl.StartsWith('https://github.com/astral-sh/python-build-standalone/releases/download/20260901/')) 'pinned upstream'
    if ([IO.File]::Exists("$PSScriptRoot\scripts\npu-lock.json")) {
        $pin = ([IO.File]::ReadAllText("$PSScriptRoot\scripts\npu-lock.json") | ConvertFrom-Json).python
        Assert-MuseCheck ($pin.sha256 -eq $script:ArchiveSha -and $pin.url -eq $script:ArchiveUrl -and $pin.size -eq $script:ArchiveSize) 'NPU archive agreement'
        $pins = $script:NativePins['3.12.14'] + $script:VcPins
        foreach ($f in $pin.files.PSObject.Properties) {
            Assert-MuseCheck ($pins[$f.Name] -eq $f.Value.sha256) 'NPU binary agreement'
        }
    }
}

function Test-MuseSelection {
    $base = 'C:\fixture\user'
    $programs = 'C:\fixture\programs'
    $paths = @(Get-MuseCandidates $base $programs)
    Assert-MuseCheck ($paths.Count -eq 11 -and ($paths | Where-Object {$_.Folder -notlike 'C:\fixture\*'}).Count -eq 0) 'fixed candidates only'
    function Get-MuseRegistered { return $null }
    function Test-MusePath { return $false }
    function Test-MuseRuntime([string]$Folder,[string]$Version) { return $Version -eq '3.13' }
    $chosen = Find-MuseRuntime $base $programs
    Assert-MuseCheck ($chosen -eq "$base\Programs\Python\Python313\python.exe") 'prefer trusted interpreter'
    function Test-MusePath { return $true }
    Assert-MuseThrows { Find-MuseRuntime $base $programs } 'reject modified private runtime'
    function Test-MuseRuntime { return $true }
    $chosen = Find-MuseRuntime $base $programs
    Assert-MuseCheck ($chosen -eq "$base\MuseBridge\$script:PythonBuild\python.exe") 'repeat installation'
}

function Test-MuseTrust {
    function Test-MusePath { return $true }
    function Test-MuseSigned { return $false }
    function Get-MuseHash { return 'invalid' }
    function Invoke-MuseTool { throw 'unverified code would run' }
    Assert-MuseCheck (!(Test-MuseRuntime 'D:\dummy' '3.13')) 'unsigned PSF candidate blocked'
    Assert-MuseCheck (!(Test-MuseRuntime 'D:\dummy' '3.12.14')) 'bad standalone candidate blocked'
    function Test-MuseSigned { return $true }
    function Invoke-MuseTool([string]$File,[string[]]$Values) {
        Assert-MuseCheck (($Values[0..3] -join ' ') -eq '-I -B -S -X') 'isolated probe'
        Assert-MuseCheck ($Values[-1].Contains('tkinter.Tcl()') -and $Values[-1].Contains('import pip') -and
            $Values[-1].Contains('ensurepip,venv')) 'Tk, pip and venv probe'
        return @{Code=1}
    }
    Assert-MuseCheck (!(Test-MuseRuntime 'D:\dummy' '3.13')) 'reject failed probe'
}

function Test-MuseFlow {
    $script:LaunchCount = 0
    $script:InstallCount = 0
    $script:Captured = @()
    function Write-MuseResult([int]$Code,[string]$Step,[string]$Message,[bool]$Json) {
        $script:Result = @{Code=$Code;Step=$Step;Message=$Message;Json=$Json}
        return $Code
    }
    function Test-MuseDesktop { return $true }
    function Test-MusePath { return $true }
    function Find-MuseRuntime { return $null }
    function Install-MuseRuntime { $script:InstallCount++; return 'D:\approved\python.exe' }
    function Invoke-MuseTool([string]$File,[string[]]$Values,[int]$TimeoutMs) {
        if ($File -ne 'D:\approved\python.exe' -or $TimeoutMs -ne 0) { throw 'unexpected' }
        $script:LaunchCount++
        $script:Captured = $Values
        return @{Code=3}
    }
    $code = Invoke-MuseBootstrap @('--json')
    Assert-MuseCheck ($code -eq 3 -and $script:Result.Step -eq 'python' -and $script:LaunchCount -eq 0 -and
                      $script:InstallCount -eq 0) 'check only'
    $code = Invoke-MuseBootstrap @('--apply','--interactive','--root','D:\fixture')
    Assert-MuseCheck ($code -eq 3 -and $script:InstallCount -eq 1 -and $script:LaunchCount -eq 1) 'controller exit status'
    Assert-MuseCheck (($script:Captured -join '|') -ceq "-I|-B|-X|utf8|$PSScriptRoot\deploy.py|--apply|--interactive|--root|D:\fixture") 'forward flags'
    function Find-MuseRuntime { return 'D:\approved\python.exe' }
    $code = Invoke-MuseBootstrap @('--json')
    Assert-MuseCheck ($script:LaunchCount -eq 2 -and $script:InstallCount -eq 1 -and $script:Captured[-1] -eq '--json') 'check using existing'
    $code = Invoke-MuseBootstrap @('--json','--token','secret-fixture')
    Assert-MuseCheck ($code -eq 2 -and !$script:Result.Message.Contains('secret-fixture') -and $script:Result.Json) 'redaction'
    function Find-MuseRuntime { throw 'secret-fixture' }
    $code = Invoke-MuseBootstrap @('--apply')
    Assert-MuseCheck ($code -eq 4 -and !$script:Result.Message.Contains('secret-fixture') -and $script:InstallCount -eq 1) 'no overwrite'
    function Test-MuseDesktop { return $false }
    Assert-MuseCheck ((Invoke-MuseBootstrap @('--apply')) -eq 3 -and $script:Result.Step -eq 'platform') 'no elevation'
}

Test-MuseInputs
Test-MuseArchiveGuards
Test-MuseSelection
Test-MuseTrust
Test-MuseFlow
[Console]::WriteLine("PASS $script:Passed offline checks")
