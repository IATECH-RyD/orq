<#
.SYNOPSIS
  Pasa las pruebas de la app que no necesitan Android: solo hace falta un JDK.

.DESCRIPTION
  Compila android/src/tech/novaia/orq/core/ (la lógica sin Android: secretos y sobres, qué archivos
  sirve el APK, enlaces de emparejamiento, el puente, nombres de archivo) con sus pruebas y las ejecuta.
  Las respuestas conocidas del cifrado se leen de docs/protocolo-rc-vectores.json, que escribe la
  implementación real del ordenador.
#>
param([switch]$Quiet)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
. (Join-Path $here 'tools\toolchain.ps1')

$jdk = Find-OrqJdk
$classes = Join-Path $here 'build\test'
Reset-OrqFolder $classes

$sources = @(Get-ChildItem -LiteralPath (Join-Path $here 'src\tech\novaia\orq\core') -Filter *.java) +
    @(Get-ChildItem -LiteralPath (Join-Path $here 'test') -Recurse -Filter *.java)
$list = Join-Path $here 'build\test-sources.txt'
[IO.File]::WriteAllLines($list, [string[]]($sources | ForEach-Object { '"' + $_.FullName.Replace('\', '/') + '"' }), (New-Object Text.UTF8Encoding($false)))

# Java 8, como en la app: lo que aquí compila, compila allí.
Invoke-Orq (Join-Path $jdk.Home 'bin\javac.exe') @('-encoding', 'UTF-8', '--release', '8', '-Xlint:all,-options', '-Werror', '-d', $classes, "@$list") -Quiet

$java = Join-Path $jdk.Home 'bin\java.exe'
$arguments = @('-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-cp', $classes, 'tech.novaia.orq.core.CoreTest', $repo)
if ($Quiet) {
    $lines = @(& $java @arguments)
    $code = $LASTEXITCODE
    if ($code -ne 0) { $lines | ForEach-Object { Write-Host $_ } } else { Write-Host "   $($lines[-1])" }
    exit $code
}
& $java @arguments | Out-Host
exit $LASTEXITCODE
