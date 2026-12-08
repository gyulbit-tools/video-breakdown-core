import io, runpy, sys, unittest
from fractions import Fraction
from types import SimpleNamespace
from contextlib import redirect_stdout
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(sys.argv.pop(1)).resolve()
class R4(unittest.TestCase):
    def test_empty_video(self):
        main = runpy.run_path(str(SCRIPTS / 'flash.py'))['main']
        with patch.object(sys, 'argv', ['flash.py', '.', '--video=']), redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as stop:
                main()
        self.assertEqual(stop.exception.code, 2)
        self.assertIn('--video', err.getvalue())
    def test_no_picture_advice(self):
        module = runpy.run_path(str(SCRIPTS / 'vbrules.py'))
        opening = module['_open_display']
        info = dict(tracks=['2 audio tracks'], picture=None)
        with patch.dict(opening.__globals__, track_info=lambda path: info):
            with self.assertRaises(SystemExit) as stop:
                opening('audio.mkv')
        self.assertIn('moving-picture', str(stop.exception))
        self.assertNotIn('--fix', str(stop.exception))
    def test_short_clip_boundary(self):
        flash = runpy.run_path(str(SCRIPTS / 'flash.py'))
        main = flash['main']
        for levels in ([80, 80, 235], [80, 80, 235, 80]):
            display = SimpleNamespace(timestamps=list(range(len(levels))), time_base=Fraction(1, 25), fps=25)
            output = io.StringIO()
            with patch.object(flash['rules'], 'analysis_display', return_value=display), patch.object(flash['rules'], 'frame_measures', return_value=(None, levels)), patch.object(sys, 'argv', ['flash.py', '.']), redirect_stdout(output):
                self.assertEqual(main(), 0)
            lines = output.getvalue().splitlines()
            if len(levels) == 3:
                self.assertEqual(len(lines), 1)
                self.assertIn('skipped: short brightness flashes 0', lines[0])
            else:
                self.assertEqual(len(lines), 2)
                self.assertIn('short brightness flashes 1', lines[0])
                self.assertEqual(lines[1].strip(), '0.080  1 fr  +155  maxY=235')

    def test_readme_flow(self):
        for name in ('README.md', 'README.ko.md'):
            doc = (SCRIPTS.parent / name).read_text(encoding='utf-8')
            self.assertIn('if ($flashExit -eq 2)', doc)
            self.assertIn('if ($timelineExit -eq 3)', doc)
            self.assertIn('elseif ($fixExit -ne 0)', doc)
    def test_runner_real_completion(self):
        doc = (SCRIPTS.parent / 'tests' / 'run_all.ps1').read_text(encoding='utf-8')
        self.assertIn('checked 19 candidate times and frame counts', doc)
        self.assertIn('600, 30000', doc)
if __name__ == '__main__': unittest.main(verbosity=2)
