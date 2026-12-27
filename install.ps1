# Windows PowerShell 5.1 / PowerShell 7, x64. No PATH search, no shell evaluation.
$script:BootstrapDir = $PSScriptRoot
$script:PythonBuild = 'python-3.12.14-20260901'
$script:ArchiveUrl = 'https://github.com/astral-sh/python-build-standalone/releases/download/20260901/cpython-3.12.14%2B20260901-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
$script:ArchiveSha = '7c45c9622400d578709a9b2cddbe8124cc21d382409d9f13406d706d28e31b14'
$script:ArchiveSize = 21980728
$script:VcPins = @{
    'vcruntime140.dll' = 'd5e4d9a3e835fa679450145d6a7d94e36573a509317111904d9b3712c30d9066'
    'vcruntime140_1.dll' = '1f2d41c4aa5db0bc33ebf7b66d72943a817d7ce6cbe880502a9403823633093f'
}
# The 3.12 archive and native runtime hashes match scripts/npu-lock.json.
$script:NativePins = @{
    '3.12.14' = @{
        'python.exe' = '1a967738a234a3bd90e8fa8b925e20a994326e1eb8b74913026a9449a933e6db'
        'pythonw.exe' = '9f8994b0dae525935f62749023202b79e7937d010bb884cf97172148ef372712'
        'python3.dll' = 'cd42200fb3a7d5bda472d617e1e7a5515798ff0a0a827b9e3aef42acc87347ed'
        'python312.dll' = '46561f1d4e29afed8db6b8bcde7be110d56d6598ae78cc0cf10b2db8360d9c5e'
    }
    '3.14.7' = @{
        'python.exe' = '716fbcb56cb6753dd9ea9f7acb3f988e9c4ba65ab492cb32b9bcd0ab81938737'
        'pythonw.exe' = '8127354713fac0a696ba62f81bc39e1370cdb0c26c2bd7b5dc83f438e6268944'
        'python3.dll' = '1db16d59305f6d649d5928c64316191840c5cb2ff4ea573cf9f6fd918d6d68a4'
        'python314.dll' = '35102ab6a873e60f3f394de5743c24535174c183c8916780edb8742604c17b2d'
    }
}
$script:Probe = "import sys,sysconfig,pathlib,tkinter,ensurepip,venv;sys.path.append(str(pathlib.Path(sys.base_prefix)/'Lib'/'site-packages'));import pip;ok=(sys.implementation.name=='cpython' and sys.version_info[:2] in [(3,12),(3,13),(3,14)] and sysconfig.get_platform()=='win-amd64' and sys.maxsize>2**32 and not sysconfig.get_config_var('Py_GIL_DISABLED') and sys.prefix==sys.base_prefix and tkinter.Tcl().eval('info patchlevel') and ensurepip.version() and pip.__version__);sys.exit(0 if ok else 1)"

function Read-MuseOptions([string[]]$Values) {
    $seen = @{}
    for ($i = 0; $i -lt $Values.Count; $i++) {
        $name = $Values[$i]
        if ($name -cnotin @('--apply','--json','--root','--server','--port','--key','--interactive','--messaging-only','--alpha-exe') -or
            $seen.ContainsKey($name)) { throw 'argument' }
        $seen[$name] = $true
        if ($name -cin @('--apply','--json','--interactive','--messaging-only')) { continue }
        $i++
        if ($i -ge $Values.Count) { throw 'argument' }
        $value = $Values[$i]
        if ([string]::IsNullOrWhiteSpace($value) -or $value.StartsWith('-') -or $value -match '[\x00-\x1f"]') { throw 'argument' }
        if ($name -eq '--port' -and ($value -notmatch '^\d{1,5}$' -or [int]$value -lt 1 -or [int]$value -gt 65535)) { throw 'port' }
        if ($name -eq '--server' -and $value -notmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9_.-]*$') { throw 'server' }
        if ($name -eq '--alpha-exe' -and $value -notmatch '[\\/]Alpha\.exe$') { throw 'alpha' }
        if ($name -in @('--root','--key','--alpha-exe') -and ($value -notmatch '^[A-Za-z]:[\\/]' -or
            $value.Substring(2) -match '[:*?"<>|]' -or $value -match '(^|[\\/])\.\.?([\\/]|$)')) { throw 'path' }
    }
    if ($seen['--interactive'] -and !$seen['--apply']) { throw 'interactive' }
    if ($seen['--alpha-exe'] -and $seen['--messaging-only']) { throw 'mode' }
    if (($seen['--port'] -or $seen['--key']) -and !$seen['--server']) { throw 'server' }
    return $seen
}

function Test-MusePath([string]$Name, [switch]$Directory) {
    if ($Name -notmatch '^[a-zA-Z]:\\' -or [IO.Path]::GetFullPath($Name) -ne $Name -or
        [IO.DriveInfo]::new([IO.Path]::GetPathRoot($Name)).DriveType -ne 'Fixed') { throw 'local path' }
    $item = $Name
    $exists = $true
    while ($item) {
        try {
            $attrs = [IO.File]::GetAttributes($item)
            if ($attrs -band [IO.FileAttributes]::ReparsePoint) { throw 'link' }
            $folder = [bool]($attrs -band [IO.FileAttributes]::Directory)
            if ($folder -ne ($item -ne $Name -or [bool]$Directory)) { throw 'type' }
        } catch [IO.FileNotFoundException] { $exists = $false }
          catch [IO.DirectoryNotFoundException] { $exists = $false }
        $item = [IO.Path]::GetDirectoryName($item)
    }
    return $exists
}

function Get-MuseHash([string]$File) {
    if (!(Test-MusePath $File)) { throw 'missing' }
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($File)
    try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','').ToLowerInvariant() }
    finally { $stream.Dispose(); $sha.Dispose() }
}

function ConvertTo-MuseArgument([string]$Value) {
    if ($Value -match '[\x00-\x1f"]') { throw 'argument' }
    # All arguments are quoted. Double trailing backslashes before the closing quote.
    return '"' + ($Value -replace '(\\+)$','$1$1') + '"'
}

function New-MuseProcessInfo([string]$File, [string[]]$Values, [bool]$Capture) {
    $system = [Environment]::SystemDirectory
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $File
    $info.WorkingDirectory = $system
    $info.UseShellExecute = $false
    $info.Arguments = (($Values | ForEach-Object { ConvertTo-MuseArgument $_ }) -join ' ')
    $info.CreateNoWindow = $Capture
    $info.RedirectStandardOutput = $Capture
    $info.RedirectStandardError = $true
    foreach ($key in @($info.EnvironmentVariables.Keys)) {
        if ($key -match '^(PYTHON|PIP_|TCL_|TK_|SSLKEYLOG|MUSEGADGET_|TAR_|BSDTAR_|OPENSSL_|VIRTUAL_ENV|__PYVENV_)') {
            $info.EnvironmentVariables.Remove($key)
        }
    }
    $info.EnvironmentVariables['PATH'] = "$system;$system\WindowsPowerShell\v1.0;$system\OpenSSH;$([IO.Path]::GetDirectoryName($system))"
    $info.EnvironmentVariables['COMSPEC'] = "$system\cmd.exe"
    $info.EnvironmentVariables['PSModulePath'] = "$system\WindowsPowerShell\v1.0\Modules"
    $info.EnvironmentVariables['PIP_CONFIG_FILE'] = 'NUL'
    return $info
}

function Invoke-MuseTool([string]$File, [string[]]$Values, [int]$TimeoutMs = 30000) {
    $proc = [Diagnostics.Process]::new()
    try {
        $proc.StartInfo = New-MuseProcessInfo $File $Values ($TimeoutMs -gt 0)
        if (!$proc.Start()) { throw 'start' }
        $errors = $proc.StandardError.ReadToEndAsync()
        $output = ''
        if ($TimeoutMs -gt 0) {
            $read = $proc.StandardOutput.ReadToEndAsync()
            if (!$proc.WaitForExit($TimeoutMs)) {
                $proc.Kill()
                throw 'timeout'
            }
            $output = $read.GetAwaiter().GetResult()
        } else {
            # Preserve the controller's stdout and keyboard. Never parse it as a command.
            $proc.WaitForExit()
        }
        [void]$errors.GetAwaiter().GetResult()
        return @{Code=$proc.ExitCode; Output=$output}
    } finally { $proc.Dispose() }
}

function Test-MuseSigned([string]$File) {
    if (!(Test-MusePath $File)) { return $false }
    $sig = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $File
    return ($sig.Status -eq 'Valid' -and
        $sig.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false) -ceq 'Python Software Foundation')
}

function Test-MuseRuntime([string]$Folder, [string]$Version) {
    if (!(Test-MusePath $Folder -Directory)) { return $false }
    if ($script:NativePins.ContainsKey($Version)) {
        $pins = $script:NativePins[$Version] + $script:VcPins
        foreach ($file in $pins.Keys) {
            if ((Get-MuseHash "$Folder\$file") -ne $pins[$file]) { return $false }
        }
    } else {
        $dll = 'python' + $Version.Replace('.','') + '.dll'
        foreach ($file in @('python.exe','pythonw.exe',$dll)) {
            if (!(Test-MuseSigned "$Folder\$file")) { return $false }
        }
    }
    foreach ($file in @('Lib\os.py','Lib\venv\__init__.py','Lib\tkinter\__init__.py',
                        'Lib\site-packages\pip\__init__.py','Lib\ensurepip\__init__.py','DLLs\_tkinter.pyd')) {
        if (!(Test-MusePath "$Folder\$file")) { return $false }
    }
    $probe = Invoke-MuseTool "$Folder\python.exe" @('-I','-B','-S','-X','utf8','-c',$script:Probe)
    return $probe.Code -eq 0
}

function Get-MuseCandidates([string]$Local, [string]$Programs) {
    foreach ($v in @('3.14','3.13','3.12')) {
        $short = $v.Replace('.','')
        foreach ($folder in @("$Local\Programs\Python\Python$short","$Programs\Python$short",
                              "$Local\Python\pythoncore-$v-64")) {
            @{Folder=$folder; Version=$v}
        }
    }
    foreach ($v in @('3.12.14','3.14.7')) {
        @{Folder="$Local\uv\python\cpython-$v-windows-x86_64-none"; Version=$v}
    }
}

function Get-MuseRegistered {
    # Machine-level CPython registrations are candidates, never executable commands.
    foreach ($v in @('3.14','3.13','3.12')) {
        $key = $null
        try {
            $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SOFTWARE\Python\PythonCore\$v\InstallPath")
            if ($key) {
                $folder = $key.GetValue('', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
                if ($folder -is [string] -and $folder -match '^[A-Za-z]:\\[^%"]+') {
                    @{Folder=$folder.TrimEnd('\'); Version=$v}
                }
            }
        } catch { continue }
        finally { if ($key) { $key.Dispose() } }
    }
}

function Find-MuseRuntime([string]$Local, [string]$Programs) {
    $private = "$Local\MuseBridge\$script:PythonBuild"
    if (Test-MusePath $private -Directory) {
        if (!(Test-MuseRuntime $private '3.12.14')) { throw 'existing' }
        return "$private\python.exe"
    }
    foreach ($candidate in @((Get-MuseCandidates $Local $Programs); (Get-MuseRegistered))) {
        try {
            if (Test-MuseRuntime $candidate.Folder $candidate.Version) { return "$($candidate.Folder)\python.exe" }
        } catch { continue }
    }
    return $null
}


function Test-MuseArchive([string]$File) {
    if (!(Test-MusePath $File) -or [IO.FileInfo]::new($File).Length -ne $script:ArchiveSize -or
        (Get-MuseHash $File) -ne $script:ArchiveSha) { throw 'archive' }
}

function Save-MuseArchive([string]$File) {
    $uri = [uri]$script:ArchiveUrl
    for ($hop = 0; $hop -lt 5; $hop++) {
        if ($uri.Scheme -ne 'https' -or !$uri.IsDefaultPort -or $uri.UserInfo -or
            $uri.Host -notin @('github.com','release-assets.githubusercontent.com','objects.githubusercontent.com')) {
            throw 'host'
        }
        $request = [Net.HttpWebRequest][Net.WebRequest]::Create($uri)
        $request.AllowAutoRedirect = $false
        $request.UseDefaultCredentials = $false
        $request.Timeout = 60000
        $request.ReadWriteTimeout = 60000
        $request.UserAgent = 'MuseBridge-Bootstrap/1'
        if ($request.PSObject.Properties['SslProtocols']) {
            $request.SslProtocols = [Security.Authentication.SslProtocols]::Tls12
        }
        $response = $request.GetResponse()
        try {
            if ([int]$response.StatusCode -in @(301,302,303,307,308)) {
                $uri = [uri]::new($uri, [string]$response.Headers['Location'])
                continue
            }
            if ([int]$response.StatusCode -ne 200 -or $response.ContentLength -gt $script:ArchiveSize) { throw 'size' }
            $inputStream = $response.GetResponseStream()
            $fileStream = [IO.File]::Open($File,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
            try {
                $buf = [byte[]]::new(262144)
                while (($n = $inputStream.Read($buf,0,$buf.Length)) -gt 0) {
                    if ($fileStream.Length + $n -gt $script:ArchiveSize) { throw 'size' }
                    $fileStream.Write($buf,0,$n)
                }
            } finally { $fileStream.Dispose(); $inputStream.Dispose() }
            return
        } finally { $response.Dispose() }
    }
    throw 'redirect'
}

function Test-MuseArchiveNames([string]$Listing) {
    $found = $false
    foreach ($line in ($Listing -split '\r?\n')) {
        if (!$line) { continue }
        if (!$line.StartsWith('python/',[StringComparison]::Ordinal) -or $line -match '[:\\\x00-\x1f]' -or
            $line -match '(^|/)\.\.?(/|$)' -or $line -match '//') { throw 'member' }
        if ($line -ceq 'python/python.exe') { $found = $true }
    }
    if (!$found) { throw 'layout' }
}

function Install-MuseRuntime([string]$Local) {
    $parent = "$Local\MuseBridge"
    $final = "$parent\$script:PythonBuild"
    $tar = [Environment]::SystemDirectory + '\tar.exe'
    if (!(Test-MusePath $tar) -or (Test-MusePath $final -Directory)) { throw 'destination' }
    [void][IO.Directory]::CreateDirectory($parent)
    if (!(Test-MusePath $parent -Directory)) { throw 'parent' }
    $stage = "$parent\bootstrap-$([guid]::NewGuid().ToString('N'))"
    if (Test-MusePath $stage -Directory) { throw 'staging' }
    [void][IO.Directory]::CreateDirectory($stage)
    if (!(Test-MusePath $stage -Directory)) { throw 'staging' }
    $archive = "$stage\python.tar.gz"
    try {
        Save-MuseArchive $archive
        Test-MuseArchive $archive
        $list = Invoke-MuseTool $tar @('-tzf',$archive) 90000
        if ($list.Code) { throw 'list' }
        Test-MuseArchiveNames $list.Output
        $unpack = Invoke-MuseTool $tar @('-xzf',$archive,'-C',$stage) 180000
        if ($unpack.Code -or !(Test-MuseRuntime "$stage\python" '3.12.14')) { throw 'runtime' }
        # Directory.Move never overwrites an existing installation.
        [IO.Directory]::Move("$stage\python",$final)
        if (!(Test-MuseRuntime $final '3.12.14')) { throw 'probe' }
        return "$final\python.exe"
    } finally {
        # Remove only our downloaded file and empty private staging directory.
        # An interrupted extraction is kept separate and never considered runnable.
        if ((Test-MusePath $stage -Directory) -and [IO.Path]::GetDirectoryName($stage) -eq $parent) {
            if (Test-MusePath $archive) { [IO.File]::Delete($archive) }
            if (![IO.Directory]::GetFileSystemEntries($stage).Length) { [IO.Directory]::Delete($stage,$false) }
        }
    }
}

function Write-MuseResult([int]$Code, [string]$Step, [string]$Message, [bool]$Json) {
    if ($Json) {
        $status = @{2='invalid';3='pending';4='blocked'}[$Code]
        $data = [ordered]@{status=$status;step=$Step;message=$Message;checks=@{python=$false}}
        [Console]::WriteLine(($data | ConvertTo-Json -Compress -Depth 3))
    } else { [Console]::WriteLine("[$Step] $Message") }
    return $Code
}

function Test-MuseDesktop {
    if (![Environment]::Is64BitProcess -or [Environment]::OSVersion.Platform -ne 'Win32NT') { return $false }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return !([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-MuseBootstrap([string[]]$Values) {
    $ErrorActionPreference = 'Stop'
    $json = $Values -ccontains '--json'
    try { $options = Read-MuseOptions $Values }
    catch { return Write-MuseResult 2 'arguments' '请核对部署参数。交互模式需要 --apply，密钥只传文件路径。' $json }
    try {
        if (!(Test-MuseDesktop)) {
            return Write-MuseResult 3 'platform' '请使用 Windows 64 位普通用户终端，勿以管理员身份运行。' $json
        }
        $entry = "$script:BootstrapDir\deploy.py"
        if (!(Test-MusePath $entry)) {
            return Write-MuseResult 4 'source' '缺少同目录 deploy.py，请使用完整仓库。' $json
        }
        $local = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
        $programs = [Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)
        $python = Find-MuseRuntime $local $programs
        if (!$python) {
            if (!$options['--apply']) {
                return Write-MuseResult 3 'python' '未发现兼容的可信 Python。使用 --apply 可为当前用户准备独立运行环境。' $json
            }
            $python = Install-MuseRuntime $local
        }
        $invoke = @('-I','-B','-X','utf8',$entry) + $Values
        $controller = Invoke-MuseTool $python $invoke 0
        return [int]$controller.Code
    } catch {
        return Write-MuseResult 4 'bootstrap' '启动未完成。请检查仓库路径、网络、本机 tar.exe 和独立环境的完整性。未覆盖原安装。' $json
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    $previous = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $rc = Invoke-MuseBootstrap $args
    } finally { [Console]::OutputEncoding = $previous }
    exit $rc
}
