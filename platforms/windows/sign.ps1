# Voice Transcriber - Self-sign Windows binaries with a local Authenticode certificate.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\platforms\windows\sign.ps1
#   powershell -ExecutionPolicy Bypass -File .\platforms\windows\sign.ps1 -TrustLocally
#
# Generates a code-signing cert in Cert:\CurrentUser\My (no admin required),
# signs the installer / executable, and exports VoiceTranscriber.cer.
# Pass -TrustLocally to install the cert into Cert:\CurrentUser\Root so
# Windows SmartScreen treats the application as verified on this machine.
param (
    [string]$CertName = "Voice Transcriber",
    [string]$Target = "dist\installer\VoiceTranscriber-windows-x86_64-setup.exe",
    [switch]$TrustLocally
)

$ErrorActionPreference = "Stop"

$cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object { $_.Subject -match $CertName } | Select-Object -First 1

if (-not $cert) {
    Write-Host "Creating local code signing certificate: '$CertName'..." -ForegroundColor Cyan
    $cert = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject "CN=$CertName" `
        -CertStoreLocation "Cert:\CurrentUser\My" `
        -NotAfter (Get-Date).AddYears(5)
}

$cerPath = "VoiceTranscriber.cer"
Export-Certificate -Cert $cert -FilePath $cerPath | Out-Null
Write-Host "Public certificate exported: $cerPath" -ForegroundColor Green

if (Test-Path $Target) {
    Write-Host "Signing $Target..." -ForegroundColor Cyan
    $sig = Set-AuthenticodeSignature `
        -FilePath $Target `
        -Certificate $cert `
        -TimestampServer "http://timestamp.digicert.com"
    Write-Host "Signature: $($sig.StatusMessage)" -ForegroundColor Green
} else {
    Write-Host "Target not found: $Target (skipping binary signing)" -ForegroundColor Yellow
}

if ($TrustLocally) {
    Write-Host "Trusting certificate in Cert:\CurrentUser\Root (no admin required)..." -ForegroundColor Cyan
    Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\CurrentUser\Root" | Out-Null
    Write-Host "Certificate trusted locally. SmartScreen will now verify this binary." -ForegroundColor Green
}
