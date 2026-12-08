"""Regression checks for the public core commands and their test runner."""
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SCRIPTS = Path(sys.argv.pop(1)).resolve()
shared = runpy.run_path(str(HERE / 'test_r20261129e_regressions.py'))
ffmpeg, run, tool = (shared[name] for name in ('ffmpeg', 'run', 'tool'))
video_ms = shared['_sv']['video_ms']


class CoreR1(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='vb-core-r1-')
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def timecheck(self, video, *args):
        return tool(SCRIPTS, 'timecheck.py', video, *args, cwd=self.work)

    def flash(self, video, *args):
        return tool(SCRIPTS, 'flash.py', '.', '--video', video, *args, cwd=self.work)

    def events(self, video, *args):
        result = self.flash(video, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        rows = [re.fullmatch(r'\s*(\d+\.\d{3})\s+(\d+) fr\s+\+\d+\s+maxY=\d+', line) for line in lines[1:]]
        self.assertTrue(all(rows), result.stdout)
        self.assertTrue(lines[0].endswith(f'short brightness flashes {len(rows)}'), result.stdout)
        return [(r[1], int(r[2])) for r in rows]

    def test_flash_pts(self):
        clip = video_ms([0, 40, 120, 160, 200, 220, 240, 280], [16, 16, 235, 16, 16, 16, 16, 16])
        self.assertEqual(self.timecheck(clip).returncode, 0)
        self.assertEqual(self.events(clip), [('0.120', 1)])

    def test_flash_duration(self):
        clip = video_ms([0, 20, 40, 120, 200, 240, 260, 280, 320, 360],
                        [16, 16, 235, 235, 235, 16, 16, 16, 16, 16])
        self.assertEqual(self.timecheck(clip).returncode, 0)
        self.assertEqual(self.events(clip), [])
        self.assertEqual(self.events(clip, '--flash-max', '0.20'), [('0.040', 3)])
        self.assertEqual(self.events(clip, '--flash-max', '0.1999'), [])

    def test_strobe_boundary(self):
        for levels, start in (([235, 16] * 6, 2), ([16, 235] * 6 + [16], 3)):
            with self.subTest(first=levels[0]):
                clip = video_ms(list(range(0, len(levels) * 40, 40)), levels)
                self.assertEqual(self.events(clip), [(f'{i / 25:.3f}', 1) for i in range(start, len(levels) - 1, 2)])

    def test_afterglow_control(self):
        clip = video_ms(list(range(0, 400, 40)), [16, 16, 235, 120, 60, 16, 16, 16, 16, 16])
        self.assertEqual(self.events(clip), [('0.080', 1)])

    def test_flash_thresholds(self):
        clip = video_ms(list(range(0, 320, 40)), [16, 16, 235, 16, 16, 16, 16, 16])
        for flag, value in (('--rise', '-1'), ('--flash-max', '0'), ('--flash-max', '-0.1')):
            with self.subTest(flag=flag, value=value):
                result = self.flash(clip, flag, value)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(flag, result.stderr)
                self.assertEqual(result.stdout, '')

    def make_late(self, name):
        path = self.work / name
        ffmpeg('-f', 'lavfi', '-i', 'color=black:s=32x32:r=25:d=0.4',
               '-c:v', 'ffv1', '-output_ts_offset', '1', path)
        return path

    def test_existing_output(self):
        source, output = (self.make_late(name) for name in ('source.mkv', 'other.mkv'))
        original = source.read_bytes()
        link = self.work / 'linked.mkv'
        os.link(output, link)
        source_link = self.work / 'source-link.mkv'
        os.link(source, source_link)
        for target in (output, link, source_link, source, output.with_suffix('.mp4')):
            with self.subTest(target=target.name):
                actual = target.with_suffix('.mkv')
                before = actual.read_bytes()
                result = self.timecheck(source, '--fix', target)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('unused .mkv output', result.stderr)
                self.assertNotIn('normalising:', result.stdout)
                self.assertEqual(actual.read_bytes(), before)
        self.assertEqual(source.read_bytes(), original)

    def test_publication_race(self):
        source = self.make_late('source.mkv')
        out = self.work / 'new.mkv'
        main = runpy.run_path(str(SCRIPTS / 'timecheck.py'))['main']
        module = main.__globals__
        publish = module['publish_copy']

        def collide(temp, output, *args):
            output.write_bytes(b'concurrent output')
            return publish(temp, output, *args)

        stdout, stderr = StringIO(), StringIO()
        with patch.dict(module, publish_copy=collide), patch.object(sys, 'argv',
                ['timecheck.py', str(source), '--fix', str(out)]), redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as error:
                main()
        self.assertEqual(error.exception.code, 2)
        self.assertIn('unused .mkv output', stderr.getvalue())
        self.assertNotIn('Created copy:', stdout.getvalue())
        self.assertEqual(out.read_bytes(), b'concurrent output')
        self.assertFalse(list(self.work.glob('.timecheck-*.mkv')))

    def test_fix_paths(self):
        source = self.make_late('source.mkv')
        out = self.work / 'new.mkv'
        fixed = self.timecheck(source, '--fix', out)
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        self.assertIn(f'Created copy: {json.dumps(str(out))}', fixed.stdout.splitlines())
        self.assertTrue(out.exists())
        unused = self.work / 'unused.mkv'
        passed = self.timecheck(out, '--fix', unused, '--fps', '60')
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        self.assertIn(f'Using original: {json.dumps(str(out))}', passed.stdout.splitlines())
        self.assertFalse(unused.exists())
        occupied = self.timecheck(out, '--fix', source)
        self.assertEqual(occupied.returncode, 2, occupied.stdout + occupied.stderr)

    def test_multitrack_timeline(self):
        clip = video_ms([0, 40, 80, 120, 160, 320])
        output = self.work / 'multi.mkv'
        ffmpeg('-i', clip, '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=0.36',
               '-map', '0:v', '-map', '1:a', '-map', '1:a', '-c', 'copy', output)
        result = self.timecheck(output)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('TRACKS: 2 audio tracks', result.stdout)
        self.assertIn('VFR:', result.stdout)
        self.assertIn('160.0ms', result.stdout)

    def test_audio_only(self):
        sound = self.work / 'audio-only.mkv'
        ffmpeg('-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=0.2', '-map', '0:a', '-map', '0:a',
               '-c:a', 'pcm_s16le', sound)
        probe = run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries',
                     'stream=codec_name', '-of', 'json', sound])
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(json.loads(probe.stdout)['streams'], [{'codec_name': 'pcm_s16le'}] * 2)
        result = self.timecheck(sound)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('no moving-picture video track', result.stderr)
        self.assertNotIn('--fix', result.stdout)

    def test_early_audio(self):
        source = self.work / 'intro.mkv'
        out = self.work / 'copy.mkv'
        ffmpeg('-f', 'lavfi', '-i', 'color=black:s=32x32:r=25:d=1',
               '-f', 'lavfi', '-i', r'aevalsrc=if(lt(t\,0.25)\,0.2\,0):s=48000:d=2',
               '-vf', 'setpts=PTS+1/TB', '-c:v', 'ffv1', '-c:a', 'pcm_s16le', source)
        original = source.read_bytes()
        result = self.timecheck(source, '--fix', out)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('starts 1.000 s before picture', result.stderr)
        self.assertNotIn('normalising:', result.stdout)
        self.assertFalse(out.exists())
        self.assertEqual(source.read_bytes(), original)

    def test_variation_coefficient(self):
        clip = video_ms([0, 40, 80, 120, 160, 320])
        result = self.timecheck(clip)
        self.assertEqual(result.returncode, 3)
        self.assertIn('variation coefficient 0.750', result.stdout)

    def test_documented_versions(self):
        for name in ('README.md', 'README.ko.md', 'SKILL.md'):
            with self.subTest(name=name):
                doc = (SCRIPTS.parent / name).read_text(encoding='utf-8')
                for version in ('Python 3.14.5', 'FFmpeg 9.0.1', 'ffprobe 9.0.1'):
                    self.assertTrue(version in doc, f'{name} does not give the verified version {version}')

    def test_documented_workflow(self):
        original = self.work / 'download.mkv'
        output = self.work / 'normalized copy.mkv'
        decoy = self.work / 'src.mp4'
        clip = video_ms(list(range(0, 400, 40)), [16, 16, 16, 235, 16, 16, 16, 16, 16, 16])
        ffmpeg('-itsoffset', '1', '-i', clip,
               '-f', 'lavfi', '-i', 'sine=f=500:r=48000:d=0.4',
               '-f', 'lavfi', '-i', 'sine=f=1500:r=48000:d=0.4',
               '-map', '0:v', '-map', '1:a', '-map', '2:a', '-af', 'asetpts=PTS+1/TB',
               '-c:v', 'copy', '-c:a', 'pcm_s16le', original)
        ffmpeg('-f', 'lavfi', '-i', 'color=black:s=32x32:r=25:d=0.4', '-c:v', 'libx264', decoy)
        saved, decoy_saved = original.read_bytes(), decoy.read_bytes()
        self.assertEqual(self.timecheck(original).returncode, 3)
        fixed = self.timecheck(original, '--fix', output)
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        self.assertEqual(self.timecheck(output).returncode, 0)
        self.assertEqual(self.events(decoy), [])
        self.assertEqual(self.events(output), [('0.120', 1)])
        result = run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries',
                      'stream=codec_name', '-of', 'json', output])
        self.assertEqual(json.loads(result.stdout)['streams'], [{'codec_name': 'aac'}])
        audio = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:a:0',
                                         '-f', 's16le', '-c:a', 'pcm_s16le', '-'])
        samples = [sample for sample, in struct.iter_unpack('<h', audio)][4800:14400]
        crossings = sum(a <= 0 < b for a, b in zip(samples, samples[1:]))
        self.assertTrue(95 <= crossings <= 105, crossings)  # The first track is 500 Hz, about 100 cycles in 0.2 s.
        self.assertEqual(original.read_bytes(), saved)
        self.assertEqual(decoy.read_bytes(), decoy_saved)

    def run_real600(self, scripts, python, cwd=None, **env):
        launcher = SCRIPTS.parent / 'tests' / 'real600.ps1'
        with patch.dict(os.environ, VB_PYTHON=python, **env):
            return run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                        '-File', launcher, scripts], cwd=cwd or self.work)

    def test_runner_relative_python(self):
        python = Path(sys.executable)
        result = self.run_real600(SCRIPTS, os.path.join('.', python.name), cwd=python.parent)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(result.stdout.count('checked 19 candidate times and frame counts'), 2, result.stdout)

    def test_runner_rejects_bad_rows(self):
        stub = self.work / 'scripts'
        stub.mkdir()
        (stub / 'timecheck.py').write_text('print("OK")\n', encoding='utf-8')
        (stub / 'flash.py').write_text('''import os
import sys

fault = os.environ['VB_TEST_ROW_FAULT']
if '--video' in sys.argv and ('--flash-max' not in sys.argv or fault == 'ignored_video'):
    print('short brightness flashes 0')
else:
    print('short brightness flashes 19')
    for index in range(18 if fault == 'missing' else 19):
        expected = round((10 + 31 * index) * 1001 * 600 / 30000) / 600
        offset = 0.04 if index == 0 and fault == 'time' else 0
        count = 3 if index == 0 and fault == 'length' else 4
        print(f'{expected + offset:.3f}  {count} fr  +219  maxY=235')
''', encoding='utf-8')
        for fault in ('missing', 'time', 'length', 'ignored_video'):
            with self.subTest(fault=fault):
                result = self.run_real600(stub, sys.executable, VB_TEST_ROW_FAULT=fault)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                message = ('expected a header and 19 candidate rows'
                           if fault in ('missing', 'ignored_video') else 'wrong candidate')
                self.assertIn(message, result.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
