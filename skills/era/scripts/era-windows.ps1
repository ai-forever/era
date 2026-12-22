[CmdletBinding(DefaultParameterSetName='Run')]
param(
    [Parameter(Mandatory)][string]$Config,
    [Parameter(Mandatory,ParameterSetName='Save')][switch]$Save,
    [Parameter(Mandatory,ParameterSetName='Save')][string]$Python,
    [Parameter(ParameterSetName='Save')][switch]$Replace,
    [Parameter(Mandatory,ParameterSetName='Check')][switch]$Check,
    [Parameter(Mandatory,ParameterSetName='Run')][string[]]$EraArguments
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne 'Win32NT') { throw 'Windows user protection is required.' }
$configPath = (Get-Item -LiteralPath $Config).FullName
$settings = (Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json).model_configuration
$provider = $settings.provider_config
if ($settings.model_backend -cne 'openrouter' -or $provider.api_key_env -cne 'OPENROUTER_API_KEY') {
    throw 'Use an OpenRouter configuration with its standard API key variable.'
}
if ($provider.proxy_env -and $provider.proxy_env -cne 'ERA_PROXY_URL') {
    throw 'For a protected proxy select --proxy-env ERA_PROXY_URL in setup.'
}
$configDigest = (Get-FileHash -LiteralPath $configPath -Algorithm SHA256).Hash
$sha = [Security.Cryptography.SHA256]::Create()
try { $idBytes = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($configPath.ToUpperInvariant())) }
finally { $sha.Dispose() }
$id = [BitConverter]::ToString($idBytes).Replace('-','')
$localData = $env:LOCALAPPDATA
if (!$localData) { $localData = [Environment]::GetFolderPath('LocalApplicationData') }
$profiles = Join-Path $localData 'Era\credentials'
$record = Join-Path $profiles ($id + '.protected')

function ReadSecret([string]$prompt) {
    $value = Read-Host $prompt -AsSecureString
    try {
        if ($value.Length -eq 0) { throw 'An empty value was supplied.' }
        return [Net.NetworkCredential]::new('', $value).Password
    } finally { $value.Dispose() }
}

if ($Save) {
    if ((Test-Path -LiteralPath $record) -and !$Replace) { throw 'Profile exists. To rotate it use -Save -Replace.' }
    $exe = (Get-Item -LiteralPath $Python).FullName
    if ([IO.Path]::GetFileName($exe) -ine 'python.exe' -or
        !(Test-Path -LiteralPath (Join-Path (Split-Path (Split-Path $exe)) 'pyvenv.cfg') -PathType Leaf)) {
        throw 'Select python.exe from the trusted Era installation venv.'
    }
    $payload = @{ python=$exe; config=$configDigest; key=(ReadSecret 'OpenRouter API key'); proxy=$null }
    if ($provider.proxy_env) { $payload.proxy = ReadSecret 'HTTP(S) proxy URL' }
    $secret = ConvertTo-SecureString (ConvertTo-Json $payload -Compress) -AsPlainText -Force
    try { $cipher = ConvertFrom-SecureString $secret }
    finally { $secret.Dispose() }
    [void][IO.Directory]::CreateDirectory($profiles)
    $temporary = Join-Path $profiles ([Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($temporary, $cipher)
        if ($Replace -and [IO.File]::Exists($record)) {
            # PowerShell maps a null string argument to an empty path on some hosts.
            $replacementBackup = Join-Path $profiles ([Guid]::NewGuid().ToString('N') + '.backup')
            [IO.File]::Replace($temporary, $record, $replacementBackup)
            [IO.File]::Delete($replacementBackup)
        } else { [IO.File]::Move($temporary, $record) }
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
    Write-Output 'Saved for the current Windows user.'
    return
}
if (!(Test-Path -LiteralPath $record -PathType Leaf)) { throw 'Save a profile for this configuration first.' }
$protected = ConvertTo-SecureString ([IO.File]::ReadAllText($record))
try { $saved = [Net.NetworkCredential]::new('', $protected).Password | ConvertFrom-Json }
finally { $protected.Dispose() }
if ($saved.config -cne $configDigest) { throw 'Configuration changed. Review it and use -Save -Replace to bind it again.' }
if ($Check) { Write-Output 'Protected OpenRouter profile is readable for this configuration.'; return }
if (!$EraArguments -or $EraArguments[0] -cnotin @('status','ask','clarify','follow-up','finish','interrupt') -or
    ($EraArguments | Where-Object { $_ -match '^--config($|=)' })) {
    throw 'Choose status, ask, clarify, follow-up, finish, or interrupt for this configuration.'
}
$previousKey = $env:OPENROUTER_API_KEY
$previousProxy = $env:ERA_PROXY_URL
try {
    $env:OPENROUTER_API_KEY = $saved.key
    if ($provider.proxy_env) { $env:ERA_PROXY_URL = $saved.proxy }
    & $saved.python -I -B -m era.hosts.desktop_session --config $configPath @EraArguments
    $resultCode = $LASTEXITCODE
} finally {
    $env:OPENROUTER_API_KEY = $previousKey
    $env:ERA_PROXY_URL = $previousProxy
}
exit $resultCode
