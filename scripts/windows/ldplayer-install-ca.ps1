param(
    [Parameter(Mandatory = $true)][string]$InstallDir,
    [Parameter(Mandatory = $true)][string]$CaCertPath,
    [Parameter(Mandatory = $true)][string]$CapturePython,
    [int]$Index = 0
)

$ErrorActionPreference = 'Stop'
$cert = (Resolve-Path -LiteralPath $CaCertPath).Path
$python = (Resolve-Path -LiteralPath $CapturePython).Path
$preflight = Join-Path $PSScriptRoot 'ldplayer-preflight.ps1'
$device = (& $preflight -InstallDir $InstallDir -Index $Index -Launch | ConvertFrom-Json)
if (-not $device.xhs_installed) { throw 'Xiaohongshu is not installed on this instance.' }
$adb = $device.adb_path
$serial = $device.serial
$who = (& $adb -s $serial shell 'su -c "id"' 2>&1) -join ''
if ($LASTEXITCODE -ne 0 -or $who -notmatch 'uid=0\(root\)') {
    throw 'Enable root for this LDPlayer instance and reboot it before installing the CA.'
}

# Android pre-10 system stores use the OpenSSL legacy subject hash as filename.
$hashCode = 'from cryptography import x509; import hashlib,sys; c=x509.load_pem_x509_certificate(open(sys.argv[1],"rb").read()); print(hashlib.md5(c.subject.public_bytes()).digest()[:4][::-1].hex())'
$hash = (& $python -c $hashCode $cert) -join ''
if ($LASTEXITCODE -ne 0 -or $hash -notmatch '^[0-9a-f]{8}$') {
    throw 'Could not derive the Android CA filename from the certificate.'
}

$remoteCert = '/data/local/tmp/xhs-capture-ca.pem'
$remoteScript = '/data/local/tmp/xhs-install-ca.sh'
$script = @'
#!/system/bin/sh
set -eu
source=/system/etc/security/cacerts
stage=/data/local/tmp/xhs-cacerts
cert=/data/local/tmp/xhs-capture-ca.pem
name=__HASH__.0
if grep -q ' /system/etc/security/cacerts ' /proc/mounts; then
    cmp -s "$cert" "$source/$name" && exit 0
    echo 'A different CA mount already owns this trust directory.' >&2
    exit 1
fi
mkdir -p "$stage"
if [ -e "$stage/$name" ] && ! cmp -s "$cert" "$stage/$name"; then
    echo 'A different CA with this subject hash is staged.' >&2
    exit 1
fi
cp -p "$source"/* "$stage"/
cp "$cert" "$stage/$name"
chmod 755 "$stage"
chmod 644 "$stage"/*
chcon u:object_r:system_file:s0 "$stage" "$stage"/*
mount -o bind "$stage" "$source"
cmp -s "$cert" "$source/$name"
'@.Replace('__HASH__', $hash)
$localScript = [System.IO.Path]::GetTempFileName()
try {
    [System.IO.File]::WriteAllText($localScript, $script.Replace("`r`n", "`n"), [System.Text.UTF8Encoding]::new($false))
    & $adb -s $serial push $cert $remoteCert | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not push CA to the target instance.' }
    & $adb -s $serial push $localScript $remoteScript | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not push CA install script to the target instance.' }
    & $adb -s $serial shell 'su -c "sh /data/local/tmp/xhs-install-ca.sh"' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not mount the CA into the Android system trust directory.' }
} finally {
    Remove-Item -LiteralPath $localScript -Force -ErrorAction SilentlyContinue
}
[ordered]@{ serial = $serial; ca_hash = $hash; mounted = $true } | ConvertTo-Json
