# Lo que comparten build.ps1 y test.ps1: encontrar el JDK y el SDK de Android, llamar a sus
# herramientas y la clave de firma. Se carga con punto (". tools\toolchain.ps1"), no se ejecuta.
#
# Este archivo, como los otros .ps1, se guarda en UTF-8 CON marca (BOM): Windows PowerShell 5.1 lee
# sin ella los acentos como otra cosa.

try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false) } catch { }

function Find-OrqJdk {
    # Un JDK 11 o posterior: ORQ_JDK, JAVA_HOME, el javac del PATH o una carpeta jdk* de las habituales.
    $candidates = @()
    if ($env:ORQ_JDK) { $candidates += $env:ORQ_JDK }
    if ($env:JAVA_HOME) { $candidates += $env:JAVA_HOME }
    $onPath = Get-Command javac.exe -ErrorAction SilentlyContinue
    if ($onPath) { $candidates += (Split-Path -Parent (Split-Path -Parent $onPath.Source)) }
    $roots = @((Join-Path $env:USERPROFILE 'Tools'), (Join-Path $env:ProgramFiles 'Eclipse Adoptium'), (Join-Path $env:ProgramFiles 'Java'), (Join-Path $env:ProgramFiles 'Microsoft'))
    foreach ($root in $roots) {
        if (Test-Path -LiteralPath $root) {
            $candidates += @(Get-ChildItem -LiteralPath $root -Directory -Filter 'jdk*' | Sort-Object Name -Descending | ForEach-Object { $_.FullName })
        }
    }
    foreach ($candidate in $candidates) {
        if (-not (Test-Path -LiteralPath (Join-Path $candidate 'bin\javac.exe'))) { continue }
        $version = ''
        $release = Join-Path $candidate 'release'
        if (Test-Path -LiteralPath $release) {
            foreach ($line in Get-Content -LiteralPath $release) {
                if ($line -match '^JAVA_VERSION="([^"]+)"') { $version = $Matches[1] }
            }
        }
        $major = 0
        if ($version -match '^(\d+)') { $major = [int]$Matches[1] }
        if ($major -lt 11) { continue }
        return @{ Home = $candidate; Version = $version }
    }
    throw 'No encuentro un JDK 11 o posterior. Di dónde está con la variable ORQ_JDK (o JAVA_HOME).'
}

function Find-OrqToolchain {
    param([int]$TargetSdk)
    $jdk = Find-OrqJdk
    $bin = Join-Path $jdk.Home 'bin'

    $sdk = $null
    foreach ($candidate in @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, (Join-Path $env:LOCALAPPDATA 'Android\Sdk'))) {
        if ($candidate -and (Test-Path -LiteralPath (Join-Path $candidate 'build-tools'))) { $sdk = $candidate; break }
    }
    if (-not $sdk) { throw 'No encuentro el SDK de Android. Di dónde está con la variable ANDROID_HOME.' }

    # las build-tools más nuevas que estén enteras
    $buildTools = Get-ChildItem -LiteralPath (Join-Path $sdk 'build-tools') -Directory |
        Where-Object { (Test-Path -LiteralPath (Join-Path $_.FullName 'aapt2.exe')) -and (Test-Path -LiteralPath (Join-Path $_.FullName 'lib\d8.jar')) } |
        Sort-Object { try { [version]($_.Name -replace '[^0-9.].*$', '') } catch { [version]'0.0' } } -Descending |
        Select-Object -First 1
    if (-not $buildTools) { throw "No hay build-tools en $sdk\build-tools." }
    $bt = $buildTools.FullName

    $platform = Join-Path $sdk "platforms\android-$TargetSdk"
    $found = @{
        JdkVersion = $jdk.Version
        BuildToolsVersion = $buildTools.Name
        Java = Join-Path $bin 'java.exe'
        Javac = Join-Path $bin 'javac.exe'
        Jar = Join-Path $bin 'jar.exe'
        Keytool = Join-Path $bin 'keytool.exe'
        Aapt = Join-Path $bt 'aapt.exe'
        Aapt2 = Join-Path $bt 'aapt2.exe'
        Zipalign = Join-Path $bt 'zipalign.exe'
        D8Jar = Join-Path $bt 'lib\d8.jar'
        ApksignerJar = Join-Path $bt 'lib\apksigner.jar'
        LambdaStubs = Join-Path $bt 'core-lambda-stubs.jar'
        AndroidJar = Join-Path $platform 'android.jar'
        ApiVersions = Join-Path $platform 'data\api-versions.xml'
    }
    foreach ($name in @($found.Keys)) {
        if ($name -like '*Version') { continue }
        if (-not (Test-Path -LiteralPath $found[$name])) { throw "Falta $($found[$name])" }
    }
    return $found
}

function Invoke-Orq {
    # Llama a una herramienta y para si falla. -Capture devuelve sus líneas; -Quiet solo las enseña si falla.
    param([string]$Exe, [string[]]$Arguments, [switch]$Capture, [switch]$Quiet)
    $name = [IO.Path]::GetFileNameWithoutExtension($Exe)
    if ($Capture -or $Quiet) {
        $lines = @(& $Exe @Arguments)
        if ($LASTEXITCODE -ne 0) {
            $lines | ForEach-Object { Write-Host $_ }
            throw "$name terminó con el código $LASTEXITCODE."
        }
        if ($Capture) { return $lines }
        return
    }
    & $Exe @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$name terminó con el código $LASTEXITCODE." }
}

function Reset-OrqFolder {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $Path | Out-Null
}

function Remove-OrqFile {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
}

function Test-OrqStale {
    # ¿Hay que rehacer $Target a partir de $Source?
    param([string]$Source, [string]$Target)
    if (-not (Test-Path -LiteralPath $Source)) { throw "Falta $Source" }
    if (-not (Test-Path -LiteralPath $Target)) { return $true }
    return (Get-Item -LiteralPath $Target).LastWriteTimeUtc -lt (Get-Item -LiteralPath $Source).LastWriteTimeUtc
}

function Copy-OrqFile {
    param([string]$Source, [string]$Target)
    if (-not (Test-OrqStale $Source $Target)) { return }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Target -Force
    (Get-Item -LiteralPath $Target).LastWriteTimeUtc = [DateTime]::UtcNow
}

function Convert-OrqPng {
    # Lleva un PNG cuadrado de la marca a $Pixels de lado, con su transparencia. No lo redibuja: lo reduce.
    param([string]$Source, [string]$Target, [int]$Pixels)
    if (-not (Test-OrqStale $Source $Target)) { return }
    Add-Type -AssemblyName System.Drawing
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
    $image = [System.Drawing.Image]::FromFile($Source)
    try {
        $bitmap = New-Object System.Drawing.Bitmap($Pixels, $Pixels, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
        try {
            $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
            try {
                $graphics.CompositingMode = [System.Drawing.Drawing2D.CompositingMode]::SourceCopy
                $graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
                $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
                $graphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
                $edges = New-Object System.Drawing.Imaging.ImageAttributes
                try {
                    $edges.SetWrapMode([System.Drawing.Drawing2D.WrapMode]::TileFlipXY) # sin halo oscuro en los bordes
                    $whole = New-Object System.Drawing.Rectangle(0, 0, $Pixels, $Pixels)
                    $graphics.DrawImage($image, $whole, 0, 0, $image.Width, $image.Height, [System.Drawing.GraphicsUnit]::Pixel, $edges)
                } finally { $edges.Dispose() }
            } finally { $graphics.Dispose() }
            $bitmap.Save($Target, [System.Drawing.Imaging.ImageFormat]::Png)
        } finally { $bitmap.Dispose() }
    } finally { $image.Dispose() }
}

function Get-OrqApkEntries {
    # Lo que hay dentro de un APK: nombre -> tamaño y tamaño comprimido.
    param([string]$Apk)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $entries = @{}
    $zip = [IO.Compression.ZipFile]::OpenRead($Apk)
    try {
        foreach ($entry in $zip.Entries) {
            $entries[$entry.FullName] = @{ Length = $entry.Length; Compressed = $entry.CompressedLength }
        }
    } finally { $zip.Dispose() }
    return $entries
}

function Get-OrqSigningKey {
    # La clave con la que se firma la app. Vive fuera del repositorio; si no existe, se crea.
    # Devuelve dónde está, su contraseña (que no se enseña nunca) y el SHA-256 de su certificado.
    param([string]$Keytool, [string]$Alias)
    $folder = Join-Path $env:LOCALAPPDATA 'orq\android'
    $store = Join-Path $folder 'orq-release.jks'
    $properties = Join-Path $folder 'orq-release.properties'
    $utf8 = New-Object Text.UTF8Encoding($false)

    if ((Test-Path -LiteralPath $store) -ne (Test-Path -LiteralPath $properties)) {
        throw "En $folder está el almacén de claves sin su contraseña, o al revés. No toco nada: si es la clave de una app ya instalada, recupera el archivo que falta de tu copia."
    }
    if (-not (Test-Path -LiteralPath $store)) {
        New-Item -ItemType Directory -Force -Path $folder | Out-Null
        $random = New-Object byte[] 32
        $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
        try { $generator.GetBytes($random) } finally { $generator.Dispose() }
        $password = [Convert]::ToBase64String($random).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        $text = "# La clave que firma la app de Android de orq. No la pierdas y no la compartas: android/README.md`n" +
            "storeFile=orq-release.jks`nstorePassword=$password`nkeyAlias=$Alias`nkeyPassword=$password`n"
        [IO.File]::WriteAllText($properties, $text, $utf8)
        $env:ORQ_KS_PASS = $password
        $made = $false
        try {
            # RSA de 3072 bits, válida 30 años. PKCS12: la contraseña de la clave es la del almacén.
            & $Keytool -genkeypair -keystore $store -storetype PKCS12 '-storepass:env' ORQ_KS_PASS -alias $Alias `
                -keyalg RSA -keysize 3072 -sigalg SHA256withRSA -validity 10958 -dname 'CN=orq, O=Nova IA' | Out-Host
            $made = ($LASTEXITCODE -eq 0) -and (Test-Path -LiteralPath $store)
        } finally {
            Remove-Item Env:\ORQ_KS_PASS -ErrorAction SilentlyContinue
            if (-not $made) {
                Remove-OrqFile $store
                Remove-OrqFile $properties
            }
        }
        if (-not $made) { throw 'keytool no pudo crear la clave de firma.' }
        Write-Host ''
        Write-Host '  ************************************************************************************'
        Write-Host '  Se ha creado la CLAVE DE FIRMA de la app:'
        Write-Host "    $store"
        Write-Host "    $properties"
        Write-Host '  Haz una copia de los dos archivos AHORA, en un sitio seguro y fuera de este ordenador.'
        Write-Host '  Si se pierden, ninguna versión nueva podrá instalarse sobre la app ya instalada.'
        Write-Host '  ************************************************************************************'
        Write-Host ''
    }

    $password = $null
    foreach ($line in [IO.File]::ReadAllLines($properties, $utf8)) {
        if ($line -match '^storePassword=(.+)$') { $password = $Matches[1] }
    }
    if (-not $password) { throw "No hay storePassword en $properties." }

    # el certificado (la parte pública), en PEM por la salida: su SHA-256 es el `cert` de la ficha y de assetlinks.json
    $env:ORQ_KS_PASS = $password
    try {
        $pem = Invoke-Orq $Keytool @('-exportcert', '-rfc', '-keystore', $store, '-storepass:env', 'ORQ_KS_PASS', '-alias', $Alias) -Capture
    } finally {
        Remove-Item Env:\ORQ_KS_PASS -ErrorAction SilentlyContinue
    }
    $der = [Convert]::FromBase64String((($pem | Where-Object { $_ -notmatch '^-----' }) -join ''))
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $cert = -join ($sha.ComputeHash($der) | ForEach-Object { $_.ToString('x2') }) } finally { $sha.Dispose() }
    return @{ Store = $store; Password = $password; CertSha256 = $cert }
}
