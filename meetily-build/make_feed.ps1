# Write latest.json, the update feed the Meetily fork reads, next to a signed installer.
# Publish both files in a release of the fork repo and mark it Latest:
#   https://github.com/Dreamkeeper/meetily/releases/latest/download/latest.json
param([Parameter(Mandatory)][string]$Installer, [string]$Notes = '', [string]$Repo = 'Dreamkeeper/meetily')
$ErrorActionPreference = 'Stop'
$file = Get-Item $Installer
if ($file.Name -notmatch '_(\d+\.\d+\.\d+)_x64-setup\.exe$') { throw "unexpected installer name: $($file.Name)" }
$version = $Matches[1]
$sig = "$($file.FullName).sig"
if (-not (Test-Path $sig)) { throw "no signature $sig (build with TAURI_SIGNING_PRIVATE_KEY set)" }
if ((Get-Item $sig).LastWriteTime -lt $file.LastWriteTime.AddMinutes(-1)) { throw 'the signature is older than the installer' }
$target = @{ signature = (Get-Content $sig -Raw).Trim()
             url = "https://github.com/$Repo/releases/download/v$version-dk/$($file.Name)" }
$feed = [ordered]@{ version = $version; notes = $Notes
                    pub_date = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
                    platforms = @{ 'windows-x86_64' = $target } }
$out = Join-Path $file.DirectoryName 'latest.json'
[IO.File]::WriteAllText($out, ($feed | ConvertTo-Json -Depth 5))
Write-Host "$out -> release tag v$version-dk"
