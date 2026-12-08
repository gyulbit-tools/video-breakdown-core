"""Regression checks for the r2 public core findings."""
from fractions import Fraction
from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SCRIPTS = Path(sys.argv.pop(1)).resolve()
SUPPORT = runpy.run_path(str(HERE / 'test_r20261129e_regressions.py'))
ffmpeg, run, tool, decoded = (SUPPORT[name] for name in ('ffmpeg', 'run', 'tool', 'decoded'))
video_ms = SUPPORT['_sv']['video_ms']
POWERSHELL = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File']


class CoreR2(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='vb-core-r2-')
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def timecheck(self, video, *args):
        return tool(SCRIPTS, 'timecheck.py', video, *args, cwd=self.work)

    def flash(self, *args):
        return tool(SCRIPTS, 'flash.py', *args, cwd=self.work)

    def flash_rows(self, *args):
        result = self.flash(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        header, *rows = result.stdout.splitlines()
        self.assertTrue(header.endswith(f'short brightness flashes {len(rows)}'), result.stdout)
        return [row.strip() for row in rows]

    def test_fractional_flash_values_are_visible(self):
        flash = runpy.run_path(str(SCRIPTS / 'flash.py'))
        display = SimpleNamespace(timestamps=[0, 1, 2, 3], time_base=Fraction(1, 25), fps=25)
        output = io.StringIO()
        with patch.object(flash['rules'], 'analysis_display', return_value=display), patch.object(flash['rules'], 'frame_measures', return_value=(None, [80, 80, 92.25, 80])), patch.object(sys, 'argv', ['flash.py', '.']), redirect_stdout(output):
            self.assertEqual(flash['main'](), 0)
        self.assertIn('+12.25  maxY=92.25', output.getvalue())

    def test_invalid_fps_rejected_on_passing_original(self):
        clip = video_ms(list(range(0, 240, 40)), [80] * 6)
        result = self.timecheck(clip, '--fix', self.work / 'unused.mkv', '--fps', 'nonsense')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('--fps must be a positive frame rate', result.stderr)
        self.assertFalse((self.work / 'unused.mkv').exists())

    def test_third_frame_flash(self):
        for after in (60, 80):
            with self.subTest(after=after):
                clip = video_ms(list(range(0, 240, 40)), [80, 80, 235, after, after, after])
                self.assertEqual(self.timecheck(clip).returncode, 0)
                self.assertEqual(self.flash_rows('.', '--video', clip), ['0.080  1 fr  +155  maxY=235'])

    def test_copy_timeline_warning(self):
        for end in (212, 214):
            with self.subTest(end=end):
                pts = [0, 40, 80, end, end + 40, end + 80, end + 120]
                clip = video_ms(pts, [16, 16, 235, 16, 16, 16, 16])
                out = self.work / f'copy-{end}.mkv'
                self.assertEqual(self.timecheck(clip).returncode, 3)
                fixed = self.timecheck(clip, '--fix', out)
                self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
                original_pts, _, original_base = decoded(clip)
                copy_pts, _, copy_base = decoded(out)
                self.assertGreater((original_pts[3] - original_pts[2]) * Fraction(original_base), Fraction('0.13'))
                self.assertEqual((copy_pts[5] - copy_pts[2]) * Fraction(copy_base), Fraction('0.12'))
                self.assertEqual(self.flash_rows('.', '--video', out), ['0.080  3 fr  +219  maxY=235'])
                self.assertNotIn('Copy time = original pts', fixed.stdout)
                self.assertIn('CFR grid rounding can move frame boundaries', fixed.stdout)
                self.assertIn('can add or remove flash candidates', fixed.stdout)
                help_text = self.flash('--help')
                self.assertEqual(help_text.returncode, 0)
                self.assertIn("selected video's timeline", help_text.stdout)

    def test_full_range_fix_refuses_before_encoding(self):
        for encoder in ('libx264', 'libx265'):
            with self.subTest(encoder=encoder):
                clip = self.work / f'{encoder}.mkv'
                out = self.work / f'{encoder}-copy.mkv'
                ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x64:r=25:d=0.48', '-pix_fmt', 'yuv420p',
                       '-color_range', 'pc', '-c:v', encoder, '-output_ts_offset', '1', clip)
                probed = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                              'stream=pix_fmt,color_range', '-of', 'json', clip])
                self.assertEqual(json.loads(probed.stdout)['streams'], [{'pix_fmt': 'yuvj420p', 'color_range': 'pc'}])
                original = clip.read_bytes()
                check = self.timecheck(clip)
                self.assertEqual(check.returncode, 3)
                self.assertIn('first try flash.py on the original', check.stdout)
                self.assertEqual(self.flash('.', '--video', clip).returncode, 0)
                fixed = self.timecheck(clip, '--fix', out)
                self.assertEqual(fixed.returncode, 2, fixed.stdout + fixed.stderr)
                self.assertFalse(out.exists())
                self.assertEqual(clip.read_bytes(), original)
                self.assertFalse(list(self.work.glob('.timecheck-*.mkv')))
                self.assertIn('full-range yuvj420p', fixed.stderr)
                self.assertNotIn('normalising:', fixed.stdout)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell 5.1 CP949 pipeline')
    def test_cp949_json_paths_feed_flash(self):
        launcher = self.work / 'paths.ps1'
        launcher.write_text(r'''
param($Python, $Scripts, $Video, $Out, $Label, $Expected)
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5) { throw 'Requires Windows PowerShell 5.1' }
[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(949)
$lines = @(& $Python -I -B -X utf8 "$Scripts\timecheck.py" $Video --fix $Out)
if ($LASTEXITCODE -ne 0) { throw "timecheck exit $LASTEXITCODE" }
$paths = @($lines | Where-Object { $_.StartsWith($Label) })
if ($paths.Count -ne 1) { throw "Expected one $Label line" }
$path = ConvertFrom-Json -InputObject ($paths[0].Substring($Label.Length).Trim())
if ($path -cne $Expected) { throw "CP949 JSON round trip changed the $Label path" }
$rows = @(& $Python -I -B -X utf8 "$Scripts\flash.py" . --video $path)
if ($LASTEXITCODE -ne 0 -or $rows.Count -ne 2 -or $rows[1].Trim() -cne '0.080  1 fr  +155  maxY=235') {
    throw "flash did not open the decoded $Label path: $rows"
}
''', encoding='ascii')
        clip = video_ms(list(range(0, 240, 40)), [80, 80, 235, 80, 80, 80])
        original = self.work / '\uac00\ub098 \uc601\uc0c1.mkv'
        late = self.work / '\uc9c0\uc5f0 \uc601\uc0c1.mkv'
        copy = self.work / '\ubcf5\uc0ac\ubcf8 \uc601\uc0c1.mkv'
        shutil.copyfile(clip, original)
        ffmpeg('-i', clip, '-map', '0:v', '-c', 'copy', '-output_ts_offset', '1', late)
        for video, out, label, expected in (
            (original, self.work / 'unused.mkv', 'Using original:', original),
            (late, copy, 'Created copy:', copy),
        ):
            with self.subTest(label=label):
                result = run([*POWERSHELL, launcher, sys.executable, SCRIPTS, video, out, label, expected], cwd=self.work)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_default_video_and_rise(self):
        workdir = self.work / 'media folder'
        workdir.mkdir()
        clip = video_ms(list(range(0, 240, 40)), [80, 80, 235, 80, 80, 80])
        ffmpeg('-i', clip, '-c:v', 'libx264', '-qp', '0', workdir / 'src.mp4')
        decoy = video_ms(list(range(0, 240, 40)), [80] * 6)
        ffmpeg('-i', decoy, '-c:v', 'libx264', '-qp', '0', self.work / 'src.mp4')
        self.assertEqual(self.flash_rows('.'), [])
        self.assertEqual(self.flash_rows(workdir, '--video', decoy), [])
        self.assertEqual(self.flash_rows(workdir), ['0.080  1 fr  +155  maxY=235'])
        self.assertEqual(self.flash_rows(workdir, '--rise', '154.9'), ['0.080  1 fr  +155  maxY=235'])
        self.assertEqual(self.flash_rows(workdir, '--rise', '155'), [])

    def test_flash_and_timecheck_exit_contract(self):
        late = self.work / 'late.mkv'
        audio_late = self.work / 'audio-late.mkv'
        track = 'color=black:s=32x32:r=25:d=0.4'
        ffmpeg('-f', 'lavfi', '-i', track, '-c:v', 'ffv1', '-output_ts_offset', '1', late)
        ffmpeg('-f', 'lavfi', '-i', track, '-itsoffset', '0.160', '-f', 'lavfi', '-i', 'sine=d=0.24',
               '-c:v', 'ffv1', '-c:a', 'pcm_s16le', audio_late)
        bad = video_ms([0, 40, 80, 214, 254, 294, 334])
        for video, expected in ((late, 'picture starts at 1.000s'), (audio_late, 'audio at 0.160s')):
            with self.subTest(video=video):
                check = self.timecheck(video)
                self.assertEqual(check.returncode, 3, check.stdout + check.stderr)
                self.assertIn(expected, check.stdout)
                self.assertEqual(self.flash_rows('.', '--video', video), [])
        self.assertEqual(self.timecheck(bad).returncode, 3)
        flash = self.flash('.', '--video', bad)
        self.assertEqual(flash.returncode, 1, flash.stdout + flash.stderr)
        self.assertIn('Make a constant-frame-rate copy', flash.stderr)
        self.assertIn('SKILL.md step 3', flash.stderr)
        help_text = self.flash('--help')
        self.assertEqual(help_text.returncode, 0)
        self.assertIn('Exit 1', help_text.stdout)
        self.assertIn('Exit 2', help_text.stdout)
        self.assertNotIn('exit 1, as in timecheck.py', (SCRIPTS / 'flash.py').read_text(encoding='utf-8'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell 5.1 test runner')
    def test_runner_cleanup_summary(self):
        tests = self.work / 'tests'
        tests.mkdir()
        (self.work / 'scripts').mkdir()
        shutil.copyfile(SCRIPTS.parent / 'tests' / 'run_all.ps1', tests / 'run_all.ps1')
        suite = "import sys\nprint(f'SUMMARY {len(sys.argv) - 2} pass 0 fail')\n"
        for name in ('test_r9_regressions.py', 'test_fix_verification.py'):
            (tests / name).write_text(suite, encoding='ascii')
        for name in ('test_core_r1.py', 'test_core_r2.py', 'test_core_r4.py', 'test_core_r5.py'):
            (tests / name).write_text("print('Ran 1 test in 0.001s')\nprint('OK')\n", encoding='ascii')
        (tests / 'real600.ps1').write_text(r'''
$leftover = Join-Path $env:TEMP 'leftover.txt'
Set-Content -LiteralPath $leftover -Value 'test'
if ($env:VB_TEST_LOCK -eq 'yes') {
    $global:VBTestLock = [IO.File]::Open($leftover, 'Open', 'ReadWrite', 'None')
}
if ($env:VB_TEST_REAL -ne 'empty') {
    Write-Output 'timescale 600: timecheck 0, flash 0, checked 19 candidate times and frame counts'
    Write-Output 'timescale 30000: timecheck 0, flash 0, checked 19 candidate times and frame counts'
}
exit 0
''', encoding='ascii')
        with patch.dict(os.environ, VB_PYTHON=sys.executable, VB_TEST_LOCK='no', VB_TEST_REAL='empty'):
            empty_real = run([*POWERSHELL, tests / 'run_all.ps1'], cwd=self.work)
        self.assertEqual(empty_real.returncode, 1, empty_real.stdout + empty_real.stderr)
        self.assertIn('[FAIL] real600.ps1', empty_real.stdout)
        (tests / 'test_core_r1.py').write_text("print('Ran 1 test in 0.001s')\nprint('OK (skipped=1)')\n", encoding='ascii')
        with patch.dict(os.environ, VB_PYTHON=sys.executable, VB_TEST_LOCK='no'):
            skipped = run([*POWERSHELL, tests / 'run_all.ps1'], cwd=self.work)
        self.assertEqual(skipped.returncode, 1, skipped.stdout + skipped.stderr)
        self.assertIn('[FAIL] test_core_r1.py', skipped.stdout)
        (tests / 'test_core_r1.py').write_text('', encoding='ascii')
        with patch.dict(os.environ, VB_PYTHON=sys.executable, VB_TEST_LOCK='no'):
            empty = run([*POWERSHELL, tests / 'run_all.ps1'], cwd=self.work)
        self.assertEqual(empty.returncode, 1, empty.stdout + empty.stderr)
        self.assertIn('[FAIL] test_core_r1.py', empty.stdout)
        (tests / 'test_core_r1.py').write_text("print('Ran 1 test in 0.001s')\nprint('OK')\n", encoding='ascii')
        for lock, code, summary in (('no', 0, 'ALL PASS'), ('yes', 1, 'FAILED 1')):
            with self.subTest(lock=lock), patch.dict(os.environ, VB_PYTHON=sys.executable, VB_TEST_LOCK=lock):
                result = run([*POWERSHELL, tests / 'run_all.ps1'], cwd=self.work)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertTrue(result.stdout.rstrip().endswith(summary), result.stdout + result.stderr)
                if code:
                    self.assertIn('[FAIL] temporary directory cleanup', result.stdout)
                else:
                    self.assertFalse(list(tests.glob('.run-*')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
