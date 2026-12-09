param([switch]$Install)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$compiler = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$source = Join-Path $here 'TSaR.cs'
$iconSource = Join-Path $here '..\logos\Icon.png'
$icon = Join-Path $here 'tsar.ico'
$exe = Join-Path $here 'TSaR.exe'

if (-not (Test-Path -LiteralPath $iconSource)) { throw "Icon source missing: $iconSource" }
$magick = (Get-Command magick -ErrorAction Stop).Source
& $magick $iconSource -resize 256x256 -background none -define icon:auto-resize=256,48,32,16 $icon
if ($LASTEXITCODE -ne 0) { throw "Icon conversion failed with exit code $LASTEXITCODE" }

& $compiler /nologo /target:winexe "/out:$exe" "/win32icon:$icon" /reference:System.Web.Extensions.dll /reference:System.Windows.Forms.dll $source
if ($LASTEXITCODE -ne 0) { throw "C# compiler failed with exit code $LASTEXITCODE" }

if ($Install) {
    $folder = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
    $shortcut = Join-Path $folder 'The Rust Room.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($shortcut)
    $link.TargetPath = $exe
    $link.WorkingDirectory = $here
    $link.IconLocation = $icon
    $link.Save()
    Write-Output "Installed shortcut: $shortcut"
}

Write-Output "Built: $exe"
