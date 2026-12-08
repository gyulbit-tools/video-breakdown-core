# Real-file repro: 29.97fps CFR in an mp4 with QuickTime timescale 600, a 4-frame white flash every 31 frames.
# The 0.13 s default excludes every four-frame flash. A 0.14 s cap includes all 19.
param(
  [string]$ScriptsDir = (Join-Path $PSScriptRoot '..\scripts'),
  [string]$Python = $env:VB_PYTHON
)
$Sk = (Resolve-Path -LiteralPath $ScriptsDir -ErrorAction Stop).Path
if (-not $Python) { $Python = 'python' }
$py = (Get-Command -Name $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$here = (Get-Location).Path
$invariant = [Globalization.CultureInfo]::InvariantCulture
$d = Join-Path ([IO.Path]::GetTempPath()) ("vb-real600-" + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $d -ErrorAction Stop | Out-Null
try {
  foreach ($ts in 600, 30000) {
    $w = Join-Path $d "w$ts"
    New-Item -ItemType Directory -Path $w -ErrorAction Stop | Out-Null
    Set-Location -LiteralPath $w
    ffmpeg -hide_banner -loglevel error -f lavfi -i 'color=black:s=160x90:r=30000/1001:d=20' -vf "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(mod(n\,31)\,10\,13)'" -c:v libx264 -pix_fmt yuv420p -video_track_timescale $ts 'flashes.mp4'
    if ($LASTEXITCODE -ne 0) { throw "timescale $ts fixture encode failed" }
    ffmpeg -hide_banner -loglevel error -f lavfi -i 'color=black:s=160x90:r=25:d=0.4' -c:v libx264 'src.mp4'
    if ($LASTEXITCODE -ne 0) { throw "timescale $ts decoy encode failed" }

    $timeline = & $py -I -B -X utf8 "$Sk\timecheck.py" 'flashes.mp4'
    if ($LASTEXITCODE -ne 0) { throw "timescale $ts timecheck failed: $timeline" }
    $default = @(& $py -I -B -X utf8 "$Sk\flash.py" . --video 'flashes.mp4')
    if ($LASTEXITCODE -ne 0 -or $default.Count -ne 1 -or $default[0] -notmatch 'short brightness flashes 0$') {
      throw "timescale $ts expected no candidates at the default cap: $default"
    }
    $rows = @(& $py -I -B -X utf8 "$Sk\flash.py" . --video 'flashes.mp4' --flash-max 0.14)
    if ($LASTEXITCODE -ne 0 -or $rows.Count -ne 20 -or $rows[0] -notmatch 'short brightness flashes 19$') {
      throw "timescale $ts expected a header and 19 candidate rows: $rows"
    }
    for ($i = 0; $i -lt 19; $i++) {
      $frame = 10 + 31 * $i
      # The container rounds each PTS to its track timescale, before flash prints milliseconds.
      $expected = [Math]::Round($frame * 1001.0 * $ts / 30000, [MidpointRounding]::AwayFromZero) / $ts
      $row = $rows[$i + 1]
      if ($row -notmatch '^\s*(\d+\.\d{3})\s+(\d+) fr\s+\+\d+\s+maxY=\d+$' -or [int]$Matches[2] -ne 4 -or
          [Math]::Abs([double]::Parse($Matches[1], $invariant) - $expected) -gt 0.00050001) {
        throw "timescale $ts wrong candidate at frame $frame, expected $expected s and 4 frames: $row"
      }
    }
    Write-Output "timescale $ts`: timecheck 0, flash 0, checked 19 candidate times and frame counts"
  }
} catch {
  Write-Output $_.Exception.Message
  exit 1
} finally {
  Set-Location -LiteralPath $here
  $resolved = (Resolve-Path -LiteralPath $d -ErrorAction Stop).Path
  if ($resolved -ne [IO.Path]::GetFullPath($d)) { throw "Unexpected test directory: $resolved" }
  Remove-Item -LiteralPath $resolved -Recurse -Force -ErrorAction Stop
}
exit 0
