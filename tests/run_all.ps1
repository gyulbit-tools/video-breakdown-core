# Core-only regression runner. Requires ffmpeg, ffprobe and Python with Pillow.
$Sk = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\scripts')).Path
$python = if ($env:VB_PYTHON) { $env:VB_PYTHON } else { 'python' }
$py = (Get-Command -Name $python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$oldTemp = $env:TEMP; $oldTmp = $env:TMP; $oldTmpDir = $env:TMPDIR
$tmp = Join-Path $PSScriptRoot ('.run-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp -ErrorAction Stop | Out-Null
$env:TEMP = $tmp; $env:TMP = $tmp; $env:TMPDIR = $tmp
$fail = 0
function Show($name, $ok, $detail) {
  $tag = if ($ok) { 'PASS' } else { 'FAIL' }
  Write-Output ("[{0}] {1}  {2}" -f $tag, $name, $detail)
  if (-not $ok) { $script:fail++ }
}
function Test-Summary($lines, $code) {
  $s = $lines | Where-Object { "$_".Trim() -ne '' } | Select-Object -Last 1
  $bad = @($lines | Where-Object { "$_" -match '^FAIL ' }).Count -gt 0
  return ($code -eq 0) -and (-not $bad) -and ("$s" -match '^SUMMARY (\d+) pass 0 fail\s*$') -and ([int]$Matches[1] -gt 0)
}
try {
  $r9 = @('transport_resolution_149','switched_matrix','switched_dimensions','switched_primaries','switched_transfer','switched_hdr','switched_range','switched_format','switched_unknown','switched_stable','rotation_45','rotation_90','rotation_180','frame_display_matrix','independent_holds','low_rate','grid_contract','retry_1200','retry_pal8','explicit_1200','explicit_pal8','publication_collision','publication_interrupt','publication_alias','publication_failure','cleanup_failure','wrong_slot','unreported_range','rate_extreme_fraction','rate_ntsc_fraction')
  $fix = @('alpha_one','alpha_zero','alpha_untagged','alpha_native','alpha_vp8','alpha_tracks','afd','unordered_metadata','hdr10_repeated','hdr10_unsupported','hdr10_already_cfr','icc_compare','icc_unsupported','chroma','maxcll','mastering','numeric_metadata','stable_hdr','stable_hdr_split','encoder_drops_identical','last_duration_20','last_duration_80','middle_duration_1','middle_duration_160','commit_interrupt','commit_broken_pipe','cli_pipe_before','cli_pipe_after','cli_interrupt_after_commit','interrupt_after_mkstemp','interrupt_after_mkstemp_without_deferral','fractional_end','fractional_explicit','normal_libx264','normal_libx265','normal_libvpx-vp9','normal_libaom-av1','normal_prores_ks','normal_ffv1')
  foreach ($suite in @(@('test_r9_regressions.py', $r9), @('test_fix_verification.py', $fix))) {
    $name = $suite[0]; $cases = $suite[1]
    $o = & $py -I -B -X utf8 (Join-Path $PSScriptRoot $name) $Sk @cases; $e = $LASTEXITCODE
    $o | Where-Object { $_ -match '^FAIL ' } | ForEach-Object { Write-Output "  $_" }
    $s = ($o | Where-Object { $_ -match '^SUMMARY' } | Select-Object -Last 1)
    Show $name ((Test-Summary $o $e) -and ("$s" -eq "SUMMARY $($cases.Count) pass 0 fail")) "exit $e  $s"
  }
  foreach ($name in 'test_core_r1.py', 'test_core_r2.py', 'test_core_r4.py', 'test_core_r5.py') {
    $o = & $py -I -B -X utf8 -c "import runpy,sys; sys.stderr=sys.stdout; runpy.run_path(sys.argv.pop(1), run_name='__main__')" (Join-Path $PSScriptRoot $name) $Sk; $e = $LASTEXITCODE
    $o | ForEach-Object { Write-Output $_ }
    $counts = @($o | Where-Object { "$_" -match '^Ran ([1-9][0-9]*) tests? in ' })
    Show $name (($e -eq 0) -and ($counts.Count -eq 1) -and (@($o | Where-Object { "$_" -match '^OK$' }).Count -eq 1)) "exit $e"
  }
  $o = & (Join-Path $PSScriptRoot 'real600.ps1') $Sk $py; $e = $LASTEXITCODE
  $complete = @($o | Where-Object { $_ -match '^timescale (600|30000): timecheck 0, flash 0, checked 19 candidate times and frame counts$' })
  $valid = ($complete.Count -eq 2) -and (@(600, 30000 | Where-Object { $ts = $_; @($complete | Where-Object { $_ -like "timescale ${ts}:*" }).Count -eq 1 }).Count -eq 2)
  Show 'real600.ps1' (($e -eq 0) -and $valid) ($o -join ' | ')
} finally {
  $env:TEMP = $oldTemp; $env:TMP = $oldTmp; $env:TMPDIR = $oldTmpDir
  try {
    $resolved = (Resolve-Path -LiteralPath $tmp -ErrorAction Stop).Path
    if ($resolved -ne [IO.Path]::GetFullPath($tmp) -or [IO.Path]::GetDirectoryName($resolved) -ne $PSScriptRoot) {
      throw "Unexpected test directory: $resolved"
    }
    # Python rmtree leaves the contents of any Windows junctions alone.
    $cleanup = & $py -I -B -X utf8 -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' $resolved 2>&1
    if ($LASTEXITCODE -ne 0) { throw ($cleanup -join ' ') }
  } catch {
    Show 'temporary directory cleanup' $false "$resolved $($_.Exception.Message)"
  }
}
if ($fail -eq 0) { Write-Output 'ALL PASS'; exit 0 } else { Write-Output "FAILED $fail"; exit 1 }
