$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (Test-Path -LiteralPath '.\Liuli.exe') {throw 'Choose a new build directory to keep the existing executable.'}
& 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe' /nologo /target:winexe /optimize+ /codepage:65001 /out:Liuli.exe /r:System.Security.dll /r:System.Web.Extensions.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll Tray.cs
if($LASTEXITCODE -ne 0){throw "compile"}
