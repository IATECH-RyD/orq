<#
.SYNOPSIS
  Construye la app de Android de orq: android/build/orq.apk y su ficha android/build/orq.apk.json.

.DESCRIPTION
  Sin Gradle ni bibliotecas: las herramientas de línea de órdenes del SDK de Android y un JDK.

    aapt2 compile/link  ->  javac  ->  d8  ->  classes.dex y assets  ->  zipalign  ->  apksigner

  El cliente web (relay/web/, entero) viaja dentro del APK, en assets/web/.

  La clave que firma vive FUERA del repositorio, en %LOCALAPPDATA%\orq\android\. La primera vez se
  crea sola. Si se pierde, no hay forma de actualizar la app ya instalada: lee android/README.md.

.PARAMETER RelayHost
  El host del relé cuyos enlaces https abren la app (App Links). Por defecto, el de [rc] url en la
  configuración de orq (%LOCALAPPDATA%\orq\config.toml). Otro relé empareja con orq://pair.

.PARAMETER DebugBuild
  Una app depurable (inspección de la vista web, capturas de pantalla) en build/orq-debug.apk.
  No lleva ficha: no es para publicar.

.PARAMETER SkipTests
  No pasa las pruebas (test.ps1) antes de construir.

.PARAMETER Clean
  Borra android/build/ antes de empezar.
#>
param(
    [string]$RelayHost = '',
    [switch]$DebugBuild,
    [switch]$SkipTests,
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$PackageName = 'tech.novaia.orq'
$MinSdk = 28
$TargetSdk = 34
$KeyAlias = 'orq'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$out = Join-Path $here 'build'
. (Join-Path $here 'tools\toolchain.ps1')

function Step([string]$text) { Write-Host "== $text" }

# ---- qué se construye ---------------------------------------------------------------------------------

if (-not $RelayHost) {
    # el relé de esta persona: [rc] url de la configuración de orq (solo se lee el host, nunca el token)
    $config = Join-Path $env:LOCALAPPDATA 'orq\config.toml'
    if (Test-Path $config) {
        $inRc = $false
        foreach ($line in Get-Content -LiteralPath $config -Encoding UTF8) {
            if ($line -match '^\s*\[(.+?)\]\s*$') { $inRc = ($Matches[1].Trim() -eq 'rc'); continue }
            if ($inRc -and $line -match '^\s*url\s*=\s*"https://([^/":]+)') { $RelayHost = $Matches[1].ToLowerInvariant(); break }
        }
    }
    if (-not $RelayHost) {
        throw "Di el host del relé: -RelayHost orq.tu-dominio.example (o pon url = `"https://...`" en [rc] de $config)."
    }
}

if ($RelayHost -cnotmatch '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$') {
    throw "RelayHost no es un nombre de host: '$RelayHost' (minúsculas, sin https:// ni puerto)."
}

$version = @{}
foreach ($line in Get-Content -LiteralPath (Join-Path $here 'version.properties') -Encoding UTF8) {
    if ($line -match '^\s*([A-Za-z]+)\s*=\s*(.*?)\s*$') { $version[$Matches[1]] = $Matches[2] }
}
if (-not $version.ContainsKey('code') -or $version['code'] -notmatch '^[1-9][0-9]{0,8}$') { throw 'version.properties: code tiene que ser un entero mayor que cero.' }
if (-not $version.ContainsKey('name') -or $version['name'] -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { throw 'version.properties: name tiene que ser como 0.1.0.' }
$versionCode = [int]$version['code']
$versionName = $version['name']
if ($DebugBuild) { $versionName = "$versionName-debug" }

$tools = Find-OrqToolchain -TargetSdk $TargetSdk
Step "orq $versionName (código $versionCode) para $RelayHost  ·  build-tools $($tools.BuildToolsVersion), JDK $($tools.JdkVersion)"

if ($Clean -and (Test-Path -LiteralPath $out)) { Remove-Item -LiteralPath $out -Recurse -Force }
New-Item -ItemType Directory -Force -Path $out | Out-Null

if (-not $SkipTests) {
    Step 'pruebas'
    & (Join-Path $here 'test.ps1') -Quiet
    if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallan: no se construye.' }
    # La app de punta a punta (relay/test/e2e/recorrido.mjs): el cliente web que va dentro del APK, en un
    # Chrome sin pantalla a tamaño de teléfono, pantalla por pantalla y con sus acciones (2026-12-01).
    Step 'recorrido de la app'
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Falta Node (24 o más) para el recorrido de la app.' }
    & node (Join-Path $repo 'relay/test/e2e/recorrido.mjs') | Select-Object -Last 1 | ForEach-Object { Write-Host "   $_" }
    if ($LASTEXITCODE -ne 0) { throw 'El recorrido de la app falla: no se construye.' }
}

# ---- la marca, a las medidas de Android ---------------------------------------------------------------

Step 'iconos de marca/'
$genRes = Join-Path $out 'res'
$densities = [ordered]@{ mdpi = 1.0; hdpi = 1.5; xhdpi = 2.0; xxhdpi = 3.0; xxxhdpi = 4.0 }
$brand = Join-Path $repo 'marca'
foreach ($density in $densities.Keys) {
    $scale = $densities[$density]
    # icono adaptativo: 108 dp, con la nova en la zona segura tal como viene dibujada
    Convert-OrqPng (Join-Path $brand 'app\adaptive-foreground-1024.png') (Join-Path $genRes "mipmap-$density\ic_launcher_foreground.png") ([int](108 * $scale))
    Convert-OrqPng (Join-Path $brand 'app\adaptive-monochrome-1024.png') (Join-Path $genRes "mipmap-$density\ic_launcher_monochrome.png") ([int](108 * $scale))
    # icono de aviso: 24 dp, silueta blanca
    Convert-OrqPng (Join-Path $brand 'app\notification-96.png') (Join-Path $genRes "drawable-$density\ic_notice.png") ([int](24 * $scale))
}
# el logotipo de la primera pantalla (la nova y "orq", para fondo oscuro): tal cual, sin densidad
Copy-OrqFile (Join-Path $brand 'png\orq-logo-light-1200.png') (Join-Path $genRes 'drawable-nodpi\orq_logo.png')

# ---- recursos ---------------------------------------------------------------------------------------

Step 'aapt2: recursos'
$manifest = Join-Path $out 'AndroidManifest.xml'
$manifestText = [IO.File]::ReadAllText((Join-Path $here 'AndroidManifest.xml'), [Text.Encoding]::UTF8)
if (-not $manifestText.Contains('android:host="${relayHost}"')) { throw 'AndroidManifest.xml ya no tiene android:host="${relayHost}".' }
$manifestText = $manifestText.Replace('android:host="${relayHost}"', "android:host=`"$RelayHost`"")
[IO.File]::WriteAllText($manifest, $manifestText, (New-Object Text.UTF8Encoding($false)))

$compiled = Join-Path $out 'compiled'
Reset-OrqFolder $compiled
Invoke-Orq $tools.Aapt2 @('compile', '--dir', (Join-Path $here 'res'), '-o', (Join-Path $compiled 'res.zip'))
Invoke-Orq $tools.Aapt2 @('compile', '--dir', $genRes, '-o', (Join-Path $compiled 'marca.zip'))

$genJava = Join-Path $out 'gen'
Reset-OrqFolder $genJava
$unaligned = Join-Path $out 'orq.unaligned.apk'
Remove-OrqFile $unaligned
$link = @('link', '-o', $unaligned, '-I', $tools.AndroidJar, '--manifest', $manifest, '--java', $genJava,
    '--version-code', "$versionCode", '--version-name', $versionName,
    '--min-sdk-version', "$MinSdk", '--target-sdk-version', "$TargetSdk")
if ($DebugBuild) { $link += '--debug-mode' }
$link += @((Join-Path $compiled 'res.zip'), (Join-Path $compiled 'marca.zip'))
Invoke-Orq $tools.Aapt2 $link

# ---- código -----------------------------------------------------------------------------------------

Step 'javac'
$classes = Join-Path $out 'classes'
Reset-OrqFolder $classes
$sources = @(Get-ChildItem -LiteralPath (Join-Path $here 'src') -Recurse -Filter *.java) + @(Get-ChildItem -LiteralPath $genJava -Recurse -Filter *.java)
$sourceList = Join-Path $out 'sources.txt'
[IO.File]::WriteAllLines($sourceList, [string[]]($sources | ForEach-Object { '"' + $_.FullName.Replace('\', '/') + '"' }), (New-Object Text.UTF8Encoding($false)))
# Java 8 como lenguaje y, como biblioteca, android.jar y nada más: lo que no existe en Android no compila.
Invoke-Orq $tools.Javac @('-encoding', 'UTF-8', '-source', '8', '-target', '8', '-Xlint:all,-options', '-Werror',
    '-bootclasspath', "$($tools.AndroidJar);$($tools.LambdaStubs)", '-classpath', $classes, '-d', $classes, "@$sourceList")

Step 'usos de Android posteriores al mínimo'
Invoke-Orq $tools.Java @('-Dstdout.encoding=UTF-8', (Join-Path $here 'tools\ApiCheck.java'), $classes, $tools.ApiVersions, "$MinSdk", (Join-Path $here 'api-guarded.txt'))

Step 'd8'
$classesJar = Join-Path $out 'classes.jar'
Remove-OrqFile $classesJar
Invoke-Orq $tools.Jar @('--create', '--file', $classesJar, '-C', $classes, '.')
$stage = Join-Path $out 'stage'
Reset-OrqFolder $stage
$d8 = @('-cp', $tools.D8Jar, 'com.android.tools.r8.D8', '--min-api', "$MinSdk", '--lib', $tools.AndroidJar, '--output', $stage)
if ($DebugBuild) { $d8 += '--debug' } else { $d8 += '--release' }
$d8 += $classesJar
Invoke-Orq $tools.Java $d8

# ---- lo que viaja dentro: el cliente web y las fuentes ------------------------------------------------

Step 'assets: relay/web/ y las fuentes'
$web = Join-Path $repo 'relay\web'
if (-not (Test-Path -LiteralPath (Join-Path $web 'index.html'))) { throw "No está el cliente web: $web\index.html" }
$assets = Join-Path $stage 'assets'
Copy-Item -LiteralPath $web -Destination (Join-Path $assets 'web') -Recurse -Force
$fonts = Join-Path $assets 'fonts'
New-Item -ItemType Directory -Force -Path $fonts | Out-Null
foreach ($font in 'SpaceGrotesk-Medium.ttf', 'Inter-Regular.ttf', 'Inter-Medium.ttf') {
    Copy-Item -LiteralPath (Join-Path $brand "fuentes\ttf\$font") -Destination $fonts
}
# su licencia (SIL OFL 1.1) pide que viaje con ellas
foreach ($license in 'OFL-Inter.txt', 'OFL-SpaceGrotesk.txt') {
    Copy-Item -LiteralPath (Join-Path $brand "fuentes\$license") -Destination $fonts
}

# aapt añade cada archivo con el nombre que se le da: desde la carpeta, con barras de las de Android
$staged = @(Get-ChildItem -LiteralPath $stage -Recurse -File | ForEach-Object { $_.FullName.Substring($stage.Length + 1).Replace('\', '/') })
Push-Location -LiteralPath $stage
try {
    for ($i = 0; $i -lt $staged.Count; $i += 40) {
        $batch = @($staged[$i..([Math]::Min($i + 39, $staged.Count - 1))])
        Invoke-Orq $tools.Aapt (@('add', $unaligned) + $batch) -Quiet
    }
} finally {
    Pop-Location
}

# ---- alinear y firmar -------------------------------------------------------------------------------

Step 'zipalign'
$aligned = Join-Path $out 'orq.aligned.apk'
Invoke-Orq $tools.Zipalign @('-f', '-p', '4', $unaligned, $aligned)

Step 'firma'
$key = Get-OrqSigningKey -Keytool $tools.Keytool -Alias $KeyAlias
$apkName = 'orq.apk'
if ($DebugBuild) { $apkName = 'orq-debug.apk' }
$apk = Join-Path $out $apkName
Remove-OrqFile $apk
$env:ORQ_KS_PASS = $key.Password
try {
    Invoke-Orq $tools.Java @('-jar', $tools.ApksignerJar, 'sign', '--ks', $key.Store, '--ks-key-alias', $KeyAlias,
        '--ks-pass', 'env:ORQ_KS_PASS', '--key-pass', 'env:ORQ_KS_PASS',
        '--v1-signing-enabled', 'false', '--v2-signing-enabled', 'true', '--v3-signing-enabled', 'true', '--v4-signing-enabled', 'false',
        '--min-sdk-version', "$MinSdk", '--out', $apk, $aligned)
} finally {
    Remove-Item Env:\ORQ_KS_PASS -ErrorAction SilentlyContinue
}
Remove-OrqFile $aligned
Remove-OrqFile $unaligned

# ---- comprobar lo que salió -------------------------------------------------------------------------

Step 'comprobaciones'
Invoke-Orq $tools.Zipalign @('-c', '-p', '4', $apk)
$verify = Invoke-Orq $tools.Java @('-jar', $tools.ApksignerJar, 'verify', '--verbose', '--print-certs', '--min-sdk-version', "$MinSdk", $apk) -Capture
if (-not ($verify -match 'Verified using v3 scheme \(APK Signature Scheme v3\): true')) { throw 'El APK no quedó firmado con el esquema v3.' }
# De Android 9 en adelante se comprueba la firma v3 y apksigner no mira más. La v2 también va dentro:
# se ve preguntando por los Android que solo entienden esa.
$verifyV2 = Invoke-Orq $tools.Java @('-jar', $tools.ApksignerJar, 'verify', '--verbose', '--min-sdk-version', '24', '--max-sdk-version', '27', $apk) -Capture
if (-not ($verifyV2 -match 'Verified using v2 scheme \(APK Signature Scheme v2\): true')) { throw 'El APK no quedó firmado con el esquema v2.' }
$certLine = $verify | Where-Object { $_ -match '^Signer #1 certificate SHA-256 digest: ([0-9a-f]{64})\s*$' } | Select-Object -First 1
if (-not $certLine) { throw 'apksigner no dijo con qué certificado está firmado.' }
$cert = ([regex]::Match($certLine, '([0-9a-f]{64})')).Groups[1].Value
if ($cert -ne $key.CertSha256) { throw 'El APK está firmado con un certificado que no es el del almacén de claves.' }

$badging = Invoke-Orq $tools.Aapt2 @('dump', 'badging', $apk) -Capture
$expected = "package: name='$PackageName' versionCode='$versionCode' versionName='$versionName'"
if (-not ($badging | Where-Object { $_.StartsWith($expected) })) { throw "El APK no dice $expected" }
if (-not ($badging -contains "sdkVersion:'$MinSdk'") -and -not ($badging -contains "minSdkVersion:'$MinSdk'")) { throw "El APK no tiene minSdk $MinSdk." }
if (-not ($badging -contains "targetSdkVersion:'$TargetSdk'")) { throw "El APK no tiene targetSdk $TargetSdk." }
$allowed = @('INTERNET', 'RECORD_AUDIO', 'POST_NOTIFICATIONS', 'FOREGROUND_SERVICE', 'FOREGROUND_SERVICE_SPECIAL_USE', 'RECEIVE_BOOT_COMPLETED', 'USE_BIOMETRIC') |
    ForEach-Object { "android.permission.$_" } | Sort-Object
$asked = @($badging | ForEach-Object { if ($_ -match "^uses-permission: name='([^']+)'") { $Matches[1] } } | Sort-Object)
if (($asked -join ',') -ne ($allowed -join ',')) { throw "Los permisos del APK no son los previstos: $($asked -join ', ')" }
$debuggable = [bool]($badging -contains 'application-debuggable')
if ($debuggable -ne [bool]$DebugBuild) { throw 'El APK es depurable y no debería (o al revés).' }

# dentro: el manifiesto, los recursos, el código, el cliente web entero y las fuentes. Nada más.
$entries = Get-OrqApkEntries $apk
$stray = @($entries.Keys | Where-Object { $_ -notmatch '^(AndroidManifest\.xml|resources\.arsc|classes\.dex|res/.+|assets/web/.+|assets/fonts/.+)$' })
if ($stray.Count -gt 0) { throw "El APK lleva archivos que no deberían estar: $($stray -join ', ')" }
if ($entries['resources.arsc'].Compressed -ne $entries['resources.arsc'].Length) { throw 'resources.arsc quedó comprimido: Android 11+ no instala el APK así.' }
$webFiles = @(Get-ChildItem -LiteralPath $web -Recurse -File)
foreach ($file in $webFiles) {
    $name = 'assets/web/' + $file.FullName.Substring($web.Length + 1).Replace('\', '/')
    if (-not $entries.ContainsKey($name)) { throw "Falta en el APK un archivo del cliente: $name" }
    if ($entries[$name].Length -ne $file.Length) { throw "No coincide con relay/web/ el archivo del APK: $name" }
}
$webInApk = @($entries.Keys | Where-Object { $_.StartsWith('assets/web/') })
if ($webInApk.Count -ne $webFiles.Count) { throw 'El APK lleva en assets/web/ archivos que no están en relay/web/.' }

$bytes = (Get-Item -LiteralPath $apk).Length
if ($bytes -gt 64MB) { throw 'El APK pasa de 64 MB: el relé no lo acepta.' }
$sha256 = (Get-FileHash -LiteralPath $apk -Algorithm SHA256).Hash.ToLowerInvariant()

# ---- la ficha con la que el ordenador lo publica en el relé (PUT /pc/app) -----------------------------

$sidecar = "$apk.json"
if ($DebugBuild) {
    Remove-OrqFile $sidecar
} else {
    $json = '{"code":' + $versionCode + ',"name":"' + $versionName + '","package":"' + $PackageName + '","cert":"' + $cert + '","sha256":"' + $sha256 + '","bytes":' + $bytes + '}'
    [IO.File]::WriteAllText($sidecar, $json + "`n", (New-Object Text.UTF8Encoding($false)))
}

Write-Host ''
Write-Host "  $apk"
Write-Host "  $bytes bytes ($([Math]::Round($bytes / 1MB, 2)) MB), $($webFiles.Count) archivos del cliente web dentro"
Write-Host "  versión $versionName (código $versionCode), Android $MinSdk+ (targetSdk $TargetSdk), enlaces de $RelayHost"
Write-Host "  sha256      $sha256"
Write-Host "  certificado $cert"
Write-Host "  clave de firma: $($key.Store)  (guárdala: sin ella no hay actualizaciones)"
if ($DebugBuild) { Write-Host '  DEPURABLE: para probar, no para publicar.' }
