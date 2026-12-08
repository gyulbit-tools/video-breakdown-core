import os, runpy, subprocess, sys, tempfile, unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(sys.argv.pop(1)).resolve()
ROOT = SCRIPTS.parent
class R5(unittest.TestCase):
    def test_boundary(self):
        f = runpy.run_path(str(SCRIPTS / "flash.py"))["flash_events"]
        d = SimpleNamespace(timestamps=[0,1,2,3], time_base=Fraction(1,25))
        self.assertEqual(list(f([55.0117,55.0117,67.0117,55.0117], d, 12, Fraction(13,100))), [])
        self.assertEqual(len(list(f([55.0117,55.0117,67.0118,55.0117], d, 12, Fraction(13,100)))), 1)
    def test_empty_fix(self):
        for video in ("missing.mkv", ""):
            p = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / "timecheck.py"), video, "--fix="], capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)
            self.assertIn("--fix", p.stderr)
    def test_real_media(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            for scenario in ("success", "normalize", "refuse"):
                video = t / (scenario + ".mkv")
                cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=25:d=0.48"]
                if scenario != "success":
                    cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=0.48", "-map", "0:v", "-map", "1:a", "-map", "1:a", "-c:a", "aac"]
                cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
                if scenario != "normalize": cmd += ["-color_range", "pc"]
                if scenario == "success": cmd += ["-output_ts_offset", "1"]
                subprocess.run(cmd + [str(video)], check=True, capture_output=True)
                empty = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / "timecheck.py"), str(video), "--fix="], capture_output=True, text=True)
                self.assertEqual(empty.returncode, 2, empty.stdout + empty.stderr)
                self.assertIn("--fix must not be empty", empty.stderr)
                for name in ("README.md", "README.ko.md"):
                    with self.subTest(scenario=scenario, name=name):
                        doc=(ROOT/name).read_text(encoding="utf-8")
                        block=doc.split("```powershell",1)[1].split("```",1)[0]
                        block=block.replace("$py = 'python'", "$py = $env:PYTEST_PY").replace("$sk = '.\\scripts'", "$sk = $env:PYTEST_SK").replace("$video = '<path-to-video>'", "$video = $env:PYTEST_VIDEO").replace("$video = '<영상 경로>'", "$video = $env:PYTEST_VIDEO").replace("'<new-unused-output.mkv>'", "(Join-Path $env:PYTEST_DIR '" + scenario + name + ".mp4')")
                        script=t/"real.ps1"; script.write_text(block,encoding="utf-8-sig")
                        env=dict(os.environ, PYTEST_PY=sys.executable, PYTEST_SK=str(SCRIPTS), PYTEST_VIDEO=str(video), PYTEST_DIR=str(t))
                        p=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-File",str(script)],capture_output=True,text=True,env=env)
                        self.assertEqual(p.returncode, 0, p.stdout+p.stderr)
                        last=p.stdout.splitlines()[-1]
                        if scenario == "refuse": self.assertIn("Known limits", last)
                        else: self.assertIn("short brightness flashes", last)
                        if scenario == "normalize": self.assertTrue((t/(scenario + name + ".mkv")).exists())
                        if scenario == "success": self.assertNotIn("normalising:", p.stdout)
    def test_readmes_execute(self):
        for name in ("README.md", "README.ko.md"):
            doc=(ROOT/name).read_text(encoding="utf-8")
            block=doc.split("```powershell",1)[1].split("```",1)[0]
            for scenario in ("success", "normalize", "refuse", "error"):
                with self.subTest(name=name, scenario=scenario), tempfile.TemporaryDirectory() as td:
                    t=Path(td); sk=t/"scripts"; sk.mkdir(); video=t/"selected input.mkv"; video.touch()
                    (sk/"flash.py").write_text("import os,sys\nprint('FLASH '+sys.argv[-1])\nsys.exit(0 if os.environ['CASE']=='success' or sys.argv[-1].endswith('selected.mkv') else 1)\n")
                    (sk/"timecheck.py").write_text("import os,sys,json\nif '--fix' not in sys.argv: print('DIAG'); sys.exit(3)\nif os.environ['CASE']=='refuse': print('REFUSED'); sys.exit(2)\nif os.environ['CASE']=='error': sys.exit(1)\nprint('Created copy: '+json.dumps(os.path.join(os.path.dirname(sys.argv[1]),'selected.mkv')))\n")
                    b=block.replace("$py = 'python'", "$py = $env:PYTEST_PY").replace("$sk = '.\\scripts'", "$sk = $env:PYTEST_SK").replace("$video = '<path-to-video>'", "$video = $env:PYTEST_VIDEO").replace("$video = '<영상 경로>'", "$video = $env:PYTEST_VIDEO").replace("'<new-unused-output.mkv>'", "(Join-Path $env:PYTEST_DIR 'requested.mp4')")
                    script=t/"run.ps1"; script.write_text(b,encoding="utf-8-sig")
                    env=dict(os.environ, CASE=scenario, PYTEST_PY=sys.executable, PYTEST_SK=str(sk), PYTEST_VIDEO=str(video), PYTEST_DIR=str(t))
                    p=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-File",str(script)],capture_output=True,text=True,env=env)
                    lines=p.stdout.splitlines()
                    if scenario == "error":
                        self.assertNotEqual(p.returncode, 0, p.stdout+p.stderr)
                        self.assertIn("Normalization failed (1)", p.stderr)
                        continue
                    self.assertEqual(p.returncode,0,p.stdout+p.stderr)
                    self.assertTrue(lines, p.stderr)
                    if scenario=="success": self.assertEqual(lines[-1], "FLASH "+str(video)); self.assertNotIn("DIAG",lines)
                    elif scenario=="normalize": self.assertEqual(lines[-1], "FLASH "+str(t/"selected.mkv"))
                    else: self.assertIn("Known limits",lines[-1])
if __name__ == "__main__": unittest.main(verbosity=2)
