"""Review reproductions of r20261129e (the timeline verdict on the nominal time axis), runnable against either scripts directory.
Standalone usage: python -I -B -X utf8 test_r20261129e_regressions.py <scripts folder>
In the public release, tests/run_all.ps1 selects core cases from other regression files.
Standalone execution of this file includes cases outside the public release that require cuts.py, reference.md, or tests/README.md and may fail.
Cases: a 240 fps video with two frames removed and a 239 fps video with the same pts get the same verdict; lossless remuxes (239 fps
MP4 to MKV, 30 fps on 1/100 s to MKV) pass; a 600 fps video with one frame removed stops all three commands, the automatic --fix rate would drop another source frame, and a --fps 1000 copy passes all three; an odd-size source keeps its dimensions when normalised; a multi-frame timeline with an unreported last duration
stops all three with that reason and reports it alongside any other timeline violation; --video naming a report of cuts.py
stops before any output; the normalising block of reference.md stops when the backup or copy name is taken or the rename fails; cuts.py
measures pal8, packed and semi-planar YUV and 15/16-bit RGB with the values of the separate commands; on Windows the measurement
children inherit the error mode that suppresses crash dialogs and the parent restores its mode after overlapping requests or a start
exception; a video with no decoded frame
stops with exit 2; the real measurement path checks its rows; --rise nan is refused by flash.py as by cuts.py; the --fix exit code
in the documents; no old rule words.
Expected behaviour: the owner decision of 2026-11-29 (r5, plan 2) in reference.md "Timeline check": a pass means the file may be
analysed on n / fps: every pts and the reported display end within one frame of n / fps and N / fps, every display length within
0.5-2 frames, exact fractions, avg_frame_rate and r_frame_rate within 0.5%; with multiple frames and an unreported last duration the
end cannot be judged, and with another reason both are shown. One rule for timecheck.py, cuts.py and flash.py. reference.md "Cuts and black
frames" (the values are those of the separate commands), cuts.py and flash.py docstrings (STOP and exit 2 when the measured rows are
not the decoded frames or there are none).
"""
import argparse
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
from threading import Event, Thread, current_thread
from unittest.mock import patch

PY = sys.executable
HERE = Path(__file__).resolve().parent
_sv = runpy.run_path(str(HERE / 'synthetic_video.py'))
decoded = _sv['decoded']
ADVICE = 'Make a constant-frame-rate copy with timecheck.py'


def run(args, cwd=None):
    return subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace')


def ffmpeg(*args, cwd=None):
    r = run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', *args], cwd=cwd)
    assert r.returncode == 0, r.stderr


def tool(scripts, name, *args, cwd=None):
    return run([PY, '-I', '-B', '-X', 'utf8', scripts / name, *args], cwd=cwd)


def three(scripts, d, video):
    return (tool(scripts, 'timecheck.py', video), tool(scripts, 'cuts.py', d, '--video', video),
            tool(scripts, 'flash.py', d, '--video', video))


def verdicts(results):
    """(exit code, reason) of each result: timecheck.py its VFR lines, cuts.py and flash.py their timeline STOP line."""
    out = []
    for k, r in enumerate(results):
        if k == 0:
            why = [l[5:] for l in r.stdout.splitlines() if l.startswith('VFR: ')]
        else:
            why = [l[6:] for l in r.stderr.splitlines() if l.startswith('STOP: ') and ADVICE in l]
        out.append((r.returncode, why))
    return out


def passes_all(results):
    return [(r.returncode, r.stdout[-200:], r.stderr[-200:]) for r in results] if any(r.returncode for r in results) else None


def stops_all(results, reason):
    """None when the exit codes are 3/1/1 and each command reports a timeline reason matching the regex."""
    got = verdicts(results)
    ok = [g[0] for g in got] == [3, 1, 1] and all(any(re.search(reason, w) for w in g[1]) for g in got)
    return None if ok else got


ENC = ['-fps_mode', 'passthrough', '-c:v', 'libx264', '-bf', '0', '-g', '1000', '-video_track_timescale', '240',
       '-movflags', 'frag_keyframe+empty_moov+default_base_moof']


def frame_hashes(video):
    out = run(['ffmpeg', '-v', 'error', '-i', video, '-map', '0:V:0', '-fps_mode', 'passthrough', '-f', 'framemd5', '-']).stdout
    return [line.split(',')[-1] for line in out.splitlines() if not line.startswith('#')]


def dropped_and_clean_same_verdict(scripts, d):
    # r20261129e E1: 240 fps with frames 120 and 360 removed has the pts, last duration, time base and rates of a 239 fps video. The
    # verdict is about the frame times, so the two files get the same one: both stay within one frame of n / 239 and pass.
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=16x16:r=240:d=2', '-vf', "select='not(eq(n,120)+eq(n,360))'", *ENC, d / 'drop.mp4')
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=16x16:r=239:d=2', *ENC, d / 'clean.mp4')
    assert decoded(d / 'drop.mp4') == decoded(d / 'clean.mp4'), 'the two files do not decode to the same timeline'
    got = [three(scripts, d, d / name) for name in ('drop.mp4', 'clean.mp4')]
    assert verdicts(got[0]) == verdicts(got[1]) and passes_all(got[0]) is None, [verdicts(g) for g in got]


def lossless_remux_passes(scripts, d):
    # r20261129e E2: copying the 239 fps MP4 to MKV (1 ms ticks) keeps the pictures, and two of its intervals become 8 ms (below two
    # frames, 8.37 ms); a 30 fps MP4 on 1/100 s copied to MKV has 30 and 40 ms intervals. Both stay within the limits and pass.
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=16x16:r=239:d=2', *ENC, d / 'clean.mp4')
    ffmpeg('-i', d / 'clean.mp4', '-c', 'copy', d / 'clean.mkv')
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=16x16:r=30', '-frames:v', '300', '-c:v', 'libx264', '-bf', '0', '-video_track_timescale', '100',
           d / 't30.mp4')
    ffmpeg('-i', d / 't30.mp4', '-c', 'copy', d / 't30.mkv')
    for source, copy in (('clean.mp4', 'clean.mkv'), ('t30.mp4', 't30.mkv')):
        hashes = frame_hashes(d / source)
        assert hashes and hashes == frame_hashes(d / copy), f'{copy} does not decode to the pictures of {source}'
        for name in (source, copy):
            bad = passes_all(three(scripts, d, d / name))
            assert bad is None, (name, bad)


def one_drop_requires_a_grid_that_keeps_all_frames(scripts, d):
    # r20261129e E3: 600 fps FFV1 MKV (1 ms ticks) with frame 46 removed: frame 48 is at 82 ms, more than one frame (1.67 ms) off
    # 80 ms. All three stop on the source. Its default fix rate maps two source
    # PTS to the same slot, so the fix must reject it. A 1 ms grid can keep both.
    ffmpeg('-f', 'lavfi', '-i', 'color=black:s=16x16:r=600', '-vf', "select='not(eq(n,46))'", '-frames:v', '140', '-fps_mode', 'passthrough',
           '-c:v', 'ffv1', d / 'one.mkv')
    bad = stops_all(three(scripts, d, d / 'one.mkv'),
                    r'^frame 48 is 82\.0ms after the first frame, more than 1 frame off its nominal time ')
    assert bad is None, bad
    fix = tool(scripts, 'timecheck.py', d / 'one.mkv', '--fix', d / 'fixed.mkv')
    assert fix.returncode == 2 and 'would drop source frame 51' in fix.stderr and not (d / 'fixed.mkv').exists(), (
        fix.returncode, fix.stdout[-300:], fix.stderr)
    higher = tool(scripts, 'timecheck.py', d / 'one.mkv', '--fix', d / 'fixed.mkv', '--fps', '1000')
    assert higher.returncode == 0 and 'OK: the copy passes' in higher.stdout, (higher.stdout, higher.stderr)
    bad = passes_all(three(scripts, d, d / 'fixed.mkv'))
    assert bad is None, bad


def unreported_end_is_reported(scripts, d):
    # r20261129e E7: 25 fps on 1 ms ticks, 400 frames, frames 100 and 300 40 ms late and 101 and 301 20 ms late: every display is within
    # the limits. Without a reported last duration the end cannot be checked, so the verdict is undecided and says so; with 40 ms it
    # passes. An 81 ms interval in the same timeline stops, and the reasons show the unreported duration next to it.
    rules = runpy.run_path(str(scripts / 'vbrules.py'))
    frames, verdict = rules['DisplayFrames'], rules['timeline_verdict']
    stamps = [40 * k for k in range(400)]
    for k, late in ((100, 40), (101, 20), (300, 40), (301, 20)):
        stamps[k] += late
    unknown = verdict(frames(Fraction(25), Fraction(1, 1000), tuple(stamps), None))
    known = verdict(frames(Fraction(25), Fraction(1, 1000), tuple(stamps), 40))
    assert unknown.status == 'undecided' and len(unknown.reasons) == 1 and 'does not report' in unknown.reasons[0], unknown
    assert 'at the end' not in unknown.reasons[0] and known.status == 'pass' and known.reasons == (), (unknown, known)
    held = list(stamps)
    held[200:] = [t + 41 for t in held[200:]]
    both = verdict(frames(Fraction(25), Fraction(1, 1000), tuple(held), None))
    alone = verdict(frames(Fraction(25), Fraction(1, 1000), tuple(held), 40))
    assert both.status == 'stop' and any('81.0ms' in w for w in both.reasons) and any('does not report' in w for w in both.reasons), both
    assert alone.status == 'stop' and not any('does not report' in w for w in alone.reasons), alone


def odd_dimensions_survive_fix(scripts, d):
    for width, height in ((17, 18), (18, 17), (17, 17)):
        source, fixed = d / 'odd.mkv', d / 'fixed.mkv'
        ffmpeg('-f', 'lavfi', '-i', f'testsrc=s={width}x{height}:r=25,format=yuv420p',
               '-frames:v', '6', '-c:v', 'ffv1', '-enc_time_base', '1/1000',
               '-bsf:v', r'setts=ts=PTS+120*gte(N\,3)', source)
        result = tool(scripts, 'timecheck.py', source, '--fix', fixed)
        assert result.returncode == 0 and 'OK: the copy passes' in result.stdout, (width, height, result)
        probe = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_entries', 'stream=width,height',
                     '-of', 'json', fixed])
        assert probe.returncode == 0, probe.stderr
        assert json.loads(probe.stdout)['streams'] == [{'width': width, 'height': height}], probe.stdout
        bad = passes_all(three(scripts, d, fixed))
        assert bad is None, bad


PICTURE_FIELDS = 'width,height,pix_fmt,color_range,color_space,color_transfer,color_primaries,bits_per_raw_sample'
CFR_INDICES = (0, 1, 2, 3, 3, 3, 3, 4, 5)


def picture_attributes(path):
    result = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_entries',
                  f'stream=codec_name,{PICTURE_FIELDS}', '-of', 'json', path])
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)['streams'][0]


def measure_detections(scripts, d, video):
    _, cuts, flash = results = three(scripts, d, video)
    assert passes_all(results) is None, passes_all(results)
    return cuts.stdout, flash.stdout


def astra_detection(scripts, d, levels, expected_dark, expected_flashes):
    # A 120 ms gap after frame 3 makes CFR repeat that picture three times.
    raw = d / 'input.gray'
    raw.write_bytes(b''.join(bytes([level]) * (19 * 21) for level in levels))
    source, requested = d / 'source.mkv', d / 'fixed.mp4'
    ffmpeg('-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '19x21', '-r', '25', '-i', raw,
           '-c:v', 'ffv1', '-color_range', 'pc', '-enc_time_base', '1/1000',
           '-bsf:v', r'setts=ts=PTS+120*gte(N\,4)', source)
    fix = tool(scripts, 'timecheck.py', source, '--fix', requested, '--fps', '25')
    assert fix.returncode == 0, (fix.stdout, fix.stderr)
    # Read the pre-change MP4 as well when running the reproducer against the earlier CLI.
    copy = requested if requested.exists() else requested.with_suffix('.mkv')
    cuts, flash = measure_detections(scripts, d, copy)
    assert flash.splitlines()[0].endswith(f'short brightness flashes {expected_flashes}'), flash
    if expected_flashes:
        assert '1 fr  +14  maxY=14' in flash, flash
    dark = [line.strip() for line in cuts.splitlines() if line.strip().startswith('dark ')]
    assert dark == [expected_dark], dark


def fix_keeps_astra_dark_span(scripts, d):
    astra_detection(scripts, d, [12] * 6, 'dark 0.00-0.36 (0.36s) minY=12.0', 0)


def fix_keeps_astra_flash(scripts, d):
    astra_detection(scripts, d, [0, 0, 14, 0, 0, 0], 'dark 0.00-0.36 (0.36s) minY=0.0', 1)


def fix_keeps_picture_samples(scripts, d):
    for width, height in ((19, 21), (20, 22)):
        for fmt, params in (('gray', 'range=full'), ('yuv420p', 'range=limited'),
                            ('yuv420p10le', 'range=limited:colorspace=bt2020nc:color_trc=smpte2084:color_primaries=bt2020'),
                            ('bgr0', 'range=full:colorspace=gbr')):
            work = d / f'{width}x{height}-{fmt}'
            work.mkdir()
            source, reference, copy = (work / f'{name}.mkv' for name in ('source', 'reference', 'fixed'))
            pattern = f'testsrc=s={width}x{height}:r=25,format={fmt},setparams={params}'
            ffmpeg('-f', 'lavfi', '-i', pattern, '-frames:v', '6', '-c:v', 'ffv1', '-enc_time_base', '1/1000',
                   '-bsf:v', r'setts=ts=PTS+120*gte(N\,4)', source)
            original = picture_attributes(source)
            assert original['pix_fmt'] == fmt, original
            if fmt == 'yuv420p10le':
                assert tuple(original[k] for k in ('color_range', 'color_space', 'color_transfer', 'color_primaries',
                                                   'bits_per_raw_sample')) == ('tv', 'bt2020nc', 'smpte2084', 'bt2020', '10'), original
            result = tool(scripts, 'timecheck.py', source, '--fix', copy, '--fps', '25')
            assert result.returncode == 0, (work.name, result.stdout, result.stderr)
            assert picture_attributes(copy) == original, work.name
            hashes = frame_hashes(source)
            assert len(hashes) == 6 and frame_hashes(copy) == [hashes[n] for n in CFR_INDICES], work.name
            # On the original gap the analysis tools stop. Compare their results on the original samples placed on a CFR grid.
            ffmpeg('-i', source, '-vf', 'fps=25', '-c:v', 'ffv1', '-pix_fmt', f'+{fmt}', reference)
            assert measure_detections(scripts, work, copy) == measure_detections(scripts, work, reference), work.name


def fix_output_name_and_crf(scripts, d):
    source = d / 'late.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=16x16:r=25', '-frames:v', '6', '-c:v', 'ffv1', '-output_ts_offset', '1', source)
    requested, copy, explicit = (d / name for name in ('fixed.m4v', 'fixed.mkv', 'explicit.MKV'))
    legacy = tool(scripts, 'timecheck.py', source, '--fix', requested, '--crf', '50')
    assert legacy.returncode == 0 and f'using {copy} instead of {requested}' in legacy.stdout, (legacy.stdout, legacy.stderr)
    assert '--crf is ignored' in legacy.stderr and copy.exists() and not requested.exists(), legacy.stderr
    plain = tool(scripts, 'timecheck.py', source, '--fix', explicit)
    assert plain.returncode == 0 and '--crf' not in plain.stderr and explicit.exists(), (plain.stdout, plain.stderr)
    assert frame_hashes(source) == frame_hashes(copy) == frame_hashes(explicit)
    saved = copy.read_bytes()
    collision = tool(scripts, 'timecheck.py', source, '--fix', requested)
    assert collision.returncode == 2 and copy.read_bytes() == saved, (collision.stdout, collision.stderr)
    saved = source.read_bytes()
    same = tool(scripts, 'timecheck.py', source, '--fix', source.with_suffix('.mp4'))
    assert same.returncode == 2 and 'unused .mkv output' in same.stderr and source.read_bytes() == saved, (same.stdout, same.stderr)


def fix_rejects_unsupported_format(scripts, d):
    source, copy = d / 'palette.mov', d / 'fixed.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc=s=20x22:r=25,format=pal8', '-frames:v', '6',
           '-c:v', 'png', '-output_ts_offset', '1', source)
    assert picture_attributes(source)['pix_fmt'] == 'pal8'
    result = tool(scripts, 'timecheck.py', source, '--fix', copy)
    assert result.returncode == 2 and 'lossless .mkv copy in source pixel format pal8' in result.stderr, (result.stdout, result.stderr)
    assert 'OK: the copy passes' not in result.stdout


def undecided_stops_all_three(scripts, d):
    source = d / 'known.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'color=black:s=16x16:r=25', '-frames:v', '5', '-c:v', 'ffv1', source)
    bad = passes_all(three(scripts, d, source))
    assert bad is None, bad
    work = d / 'undecided'
    work.mkdir()
    inject_duration = """
import runpy
import sys
from importlib.machinery import SourceFileLoader

load = SourceFileLoader.exec_module
def load_with_duration(self, module):
    load(self, module)
    if module.__name__ == 'vbrules':
        probe = module.probe_display_frames
        def without_duration(*args, **kwargs):
            return probe(*args, **kwargs)._replace(last_duration=None)
        module.probe_display_frames = without_duration

SourceFileLoader.exec_module = load_with_duration
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    results = [run([PY, '-I', '-B', '-X', 'utf8', '-c', inject_duration, scripts / name, *args])
               for name, args in (('timecheck.py', (source,)), ('cuts.py', (work, '--video', source)),
                                  ('flash.py', (work, '--video', source)))]
    reason = (r'^the decoder does not report how long the last picture is shown, so the display end '
              r'cannot be checked and the timeline cannot be judged(?:$| \()')
    bad = stops_all(results, reason)
    assert bad is None, bad
    assert all(r.stdout == '' for r in results[1:]) and not list(work.iterdir()), 'analysis published results for an undecided timeline'


def video_named_like_a_report(scripts, d):
    # r20261129e E4: `cuts.py W --video W/cuts.json` measured the video and then replaced it with JSON (exit 0). A --video that is a
    # report path (any case, a relative path, or the same file under another name) stops with STOP and exit 2 before any output, and
    # the video stays byte for byte.
    src = d / 'clip.mp4'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=32x18:r=25', '-frames:v', '25', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', src)
    work = d / 'w'
    work.mkdir()
    for name, video in (('cuts.json', 'cuts.json'), ('cuts_flash.json', 'CUTS_FLASH.JSON'), ('cuts.json', r'sub\..\cuts.json')):
        (work / 'sub').mkdir(exist_ok=True)
        target = work / name
        target.write_bytes(src.read_bytes())
        r = tool(scripts, 'cuts.py', '.', '--video', video, cwd=work)
        assert r.returncode == 2 and r.stdout == '' and r.stderr.startswith('STOP:'), (video, r.returncode, r.stdout[-200:], r.stderr[-200:])
        assert target.read_bytes() == src.read_bytes() and sorted(p.name for p in work.iterdir()) == sorted([name, 'sub']), (
            video, sorted(p.name for p in work.iterdir()))
        target.unlink()
    (work / 'cuts.json').write_bytes(src.read_bytes())
    os.link(work / 'cuts.json', work / 'linked.mp4')
    r = tool(scripts, 'cuts.py', work, '--video', work / 'linked.mp4')
    assert r.returncode == 2 and r.stdout == '' and (work / 'cuts.json').read_bytes() == src.read_bytes(), (r.returncode, r.stderr[-200:])
    (work / 'cuts.json').unlink()
    (work / 'linked.mp4').unlink()
    # Control: the same video under its own name is measured and both reports are written.
    r = tool(scripts, 'cuts.py', work, '--video', src)
    assert r.returncode == 0 and (work / 'cuts_flash.json').exists(), (r.returncode, r.stderr[-200:])


def reference_block(scripts):
    ref = (scripts.parent / 'reference.md').read_text(encoding='utf-8')
    return re.search(r'```powershell\n(.*?)```', ref.split('## Timeline check', 1)[1], re.S)[1]


def pasted(scripts, folder, block):
    """Run the block as a pasted script in folder; $py runs this Python with -B, so the run writes no __pycache__."""
    script = folder.parent / (folder.name + '.ps1')
    script.write_text(f"$py = {{ & '{PY}' -B @args }}\n$sk = '{scripts}'\nSet-Location -LiteralPath '{folder}'\n{block}\n"
                      'Write-Output "next step reached: $video"\n', encoding='utf-8-sig')
    return run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script])


def normalise_block_stops_on_rename(scripts, d):
    # r20261129e E5: with src_orig.mp4 already there, Rename-Item failed, the block went on, checked the old src_orig.mp4 (exit 0) and
    # reached the next step with the late src.mp4. The block stops when the backup name is taken or the rename fails, and leaves both
    # files as they were. Control: a free name normalises and reaches the next step.
    block = reference_block(scripts)
    caches = [scripts.parent / folder / '__pycache__' for folder in ('scripts', 'tests')]

    def cache_state():
        return {str(p): p.stat().st_mtime_ns for c in caches if c.exists() for p in c.iterdir()}
    cached = cache_state()
    late = ['-f', 'lavfi', '-i', 'testsrc2=s=64x36:r=25', '-frames:v', '25', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-output_ts_offset', '1']
    taken = d / 'taken'
    taken.mkdir()
    ffmpeg(*late, taken / 'src.mp4')
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x36:r=25', '-frames:v', '30', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', taken / 'src_orig.mp4')
    before = {p.name: p.read_bytes() for p in taken.iterdir()}
    r = pasted(scripts, taken, block)
    assert 'next step reached' not in r.stdout and r.returncode != 0, (r.returncode, r.stdout[-300:])
    assert {p.name: p.read_bytes() for p in taken.iterdir()} == before, sorted(p.name for p in taken.iterdir())
    occupied = d / 'occupied'
    occupied.mkdir()
    ffmpeg(*late, occupied / 'src.mp4')
    (occupied / 'src.mkv').write_bytes(b'previous copy')
    before = {p.name: p.read_bytes() for p in occupied.iterdir()}
    r = pasted(scripts, occupied, block)
    assert 'next step reached' not in r.stdout and r.returncode != 0, (r.returncode, r.stdout[-300:])
    assert {p.name: p.read_bytes() for p in occupied.iterdir()} == before, sorted(p.name for p in occupied.iterdir())
    locked = d / 'locked'
    locked.mkdir()
    ffmpeg(*late, locked / 'src.mp4')
    with open(locked / 'src.mp4', 'rb'):   # open without delete sharing, so Windows refuses the rename
        r = pasted(scripts, locked, block)
    assert 'next step reached' not in r.stdout and r.returncode != 0 and not (locked / 'src_orig.mp4').exists(), (r.returncode, r.stdout[-300:])
    free = d / 'free'
    free.mkdir()
    ffmpeg(*late, free / 'src.mp4')
    r = pasted(scripts, free, block)
    assert 'next step reached: src.mkv' in r.stdout and (free / 'src_orig.mp4').exists() and (free / 'src.mkv').exists(), (
        r.returncode, r.stdout[-400:], r.stderr[-300:])
    assert cache_state() == cached, 'the pasted block wrote __pycache__ files'


def separate_values(video, d):
    """(scene scores, YAVG) of video from the two separate commands of reference.md "Cuts and black frames"."""
    rules_rows = []
    work = d / ('sep_' + Path(video).stem)
    work.mkdir()
    ffmpeg('-i', video, '-map', '0:V:0', '-vf', "select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=scene.txt", '-an',
           '-f', 'null', '-', cwd=work)
    chain = 'extractplanes=y,format=gray,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=yavg.txt'
    r = run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', video, '-map', '0:V:0', '-vf', chain, '-an', '-f', 'null', '-'], cwd=work)
    if r.returncode:
        assert 'Requested planes not available' in r.stderr, r.stderr
        ffmpeg('-i', video, '-map', '0:V:0', '-vf', 'format=yuv444p,' + chain, '-an', '-f', 'null', '-', cwd=work)
    for name, key in (('scene.txt', 'lavfi.scene_score'), ('yavg.txt', 'lavfi.signalstats.YAVG')):
        rules_rows.append([float(l.split('=', 1)[1]) for l in (work / name).read_text().splitlines() if l.startswith(key + '=')])
    return rules_rows


def measures_every_pixel_format(scripts, d):
    # r20261129e E6: the split graph of cuts.py made FFmpeg exit abnormally on pal8, packed YUV, semi-planar YUV and 15/16-bit RGB, so
    # cuts.py stopped (exit 2) on files flash.py measured. Both measure them now with the values of the two separate commands, and find
    # the same one-frame flash. Controls: yuv420p, gray, 10-bit and RGB (bgr0).
    rules = runpy.run_path(str(scripts / 'vbrules.py'))
    base = d / 'base.nut'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=32x18:r=25', '-frames:v', '12', '-vf',
           "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='eq(n,5)'", '-c:v', 'ffv1', base)
    for pix in ('pal8', 'uyvy422', 'yuyv422', 'nv12', 'nv21', 'p010le', 'rgb555le', 'rgb565le', 'yuv420p', 'gray', 'yuv420p10le', 'bgr0'):
        video = d / f'{pix}.nut'
        ffmpeg('-i', base, '-pix_fmt', pix, '-c:v', 'rawvideo', video)
        display = rules['probe_display_frames'](str(video))
        scores, yavg = rules['frame_measures'](str(video), display)
        alone = rules['frame_measures'](str(video), display, scene=False)[1]
        scene_sep, yavg_sep = separate_values(video, d)
        assert scores == scene_sep and yavg == yavg_sep == alone, (pix, scores[:4], scene_sep[:4], yavg[:4], yavg_sep[:4], alone[:4])
        flash = tool(scripts, 'flash.py', d, '--video', video)
        cuts = tool(scripts, 'cuts.py', d, '--video', video)
        events = json.loads((d / 'cuts_flash.json').read_text(encoding='utf-8'))['flash_events'] if cuts.returncode == 0 else None
        assert flash.returncode == 0 and 'short brightness flashes 1' in flash.stdout and events is not None and len(events) == 1, (
            pix, flash.returncode, flash.stdout[-200:], cuts.returncode, cuts.stderr[-200:])


def no_decoded_frame_exits_2(scripts, d):
    # r20261129e E8: a y4m header with no frame stopped cuts.py and flash.py with exit 1; the documented exit for no measured frame is 2.
    empty = d / 'empty.y4m'
    empty.write_bytes(b'YUV4MPEG2 W16 H16 F25:1 Ip A1:1 C420jpeg\n')
    for name in ('cuts.py', 'flash.py'):
        r = tool(scripts, name, d, '--video', empty)
        assert (r.returncode, r.stdout, r.stderr) == (2, '', f'STOP: could not decode any display frames of {empty}\n'), (name, r)
    assert not (d / 'cuts.json').exists()


def windows_measurement_inherits_no_crash_dialog(scripts, d):
    import ctypes

    kernel32 = ctypes.windll.kernel32
    rules = runpy.run_path(str(scripts / 'vbrules.py'))
    video = d / 'v.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=32x18:r=25', '-frames:v', '5', '-c:v', 'ffv1', video)
    display = rules['probe_display_frames'](str(video))
    child_modes, wait_modes = [], []

    class ObservedPopen(subprocess.Popen):
        def __init__(self, cmd, *args, **kwargs):
            self.measurement = cmd[0] == 'ffmpeg' and '-/filter_complex' in cmd
            if self.measurement:
                child_modes.append(int(subprocess.check_output(
                    [PY, '-I', '-B', '-c', 'import ctypes; print(ctypes.windll.kernel32.GetErrorMode())'])))
            super().__init__(cmd, *args, **kwargs)

        def communicate(self, *args, **kwargs):
            if self.measurement:
                wait_modes.append(kernel32.GetErrorMode())
            return super().communicate(*args, **kwargs)

    previous = kernel32.SetErrorMode(1)
    try:
        assert kernel32.GetErrorMode() == 1
        with patch.object(subprocess, 'Popen', ObservedPopen):
            scores, yavg = rules['frame_measures'](str(video), display)
        assert kernel32.GetErrorMode() == 1
    finally:
        kernel32.SetErrorMode(previous)
    assert len(scores) == len(yavg) == display.count
    assert child_modes == [3] and wait_modes == [1], (child_modes, wait_modes)


def windows_measurement_starts_do_not_overlap(scripts, d):
    import ctypes

    kernel32 = ctypes.windll.kernel32
    first_start = runpy.run_path(str(scripts / 'vbrules.py'))['_start_measurement']
    second_start = runpy.run_path(str(scripts / 'vbrules.py'))['_start_measurement']
    first_creating, second_calling, second_creating, first_restored = (Event() for _ in range(4))
    modes, errors = {}, []
    child = [PY, '-I', '-B', '-c', 'import ctypes; print(ctypes.windll.kernel32.GetErrorMode())']

    class OrderedPopen(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            if current_thread().name == 'first':
                first_creating.set()
                assert second_calling.wait(10)
                second_creating.wait(2)
            else:
                second_creating.set()
                assert first_restored.wait(10)
            super().__init__(*args, **kwargs)

    def start(name, launch):
        try:
            if name == 'second':
                second_calling.set()
            with launch(child, d) as process:
                if name == 'first':
                    first_restored.set()
                out, err = process.communicate(timeout=10)
                assert process.returncode == 0, err
                modes[name] = int(out)
        except BaseException as exc:
            errors.append((name, repr(exc)))

    previous = kernel32.SetErrorMode(1)
    try:
        with patch.object(subprocess, 'Popen', OrderedPopen):
            first = Thread(name='first', target=start, args=('first', first_start), daemon=True)
            second = Thread(name='second', target=start, args=('second', second_start), daemon=True)
            first.start()
            ready = first_creating.wait(10)
            second.start()
            first.join(15)
            second.join(15)
            assert not (first.is_alive() or second.is_alive()), 'measurement starts did not finish'
        assert ready and not errors, (ready, errors)
        assert (modes, kernel32.GetErrorMode()) == ({'first': 3, 'second': 3}, 1), (modes, kernel32.GetErrorMode())
    finally:
        kernel32.SetErrorMode(previous)


def windows_measurement_restores_mode_on_start_exception(scripts, d):
    import ctypes

    kernel32 = ctypes.windll.kernel32
    launch = runpy.run_path(str(scripts / 'vbrules.py'))['_start_measurement']
    set_mode = kernel32.SetErrorMode

    def interrupt_after_set(mode):
        result = set_mode(mode)
        if mode == 3:
            raise KeyboardInterrupt
        return result

    previous = set_mode(1)
    try:
        with patch.object(kernel32, 'SetErrorMode', interrupt_after_set), patch.object(subprocess, 'Popen') as popen:
            try:
                launch(['unused'], d)
            except KeyboardInterrupt:
                pass
            else:
                raise AssertionError('KeyboardInterrupt did not propagate')
            popen.assert_not_called()
        assert kernel32.GetErrorMode() == 1, kernel32.GetErrorMode()
        with patch.object(subprocess, 'Popen', side_effect=OSError('creation failed')):
            try:
                launch(['unused'], d)
            except OSError as exc:
                assert str(exc) == 'creation failed', exc
            else:
                raise AssertionError('creation error did not propagate')
        assert kernel32.GetErrorMode() == 1, kernel32.GetErrorMode()
    finally:
        set_mode(previous)


def real_measurement_checks_rows(scripts, d):
    # r20261129e E9: the CLI check of measured rows replaced frame_measures as a whole, so it passed with the row check removed. Here the
    # real frame_measures runs the real FFmpeg, and only the log it reads is changed after FFmpeg writes it: a pts one tick off, a
    # dropped row in the YAVG log, or a changed scene log must raise VideoError. Control: the untouched logs give the values.
    rules = runpy.run_path(str(scripts / 'vbrules.py'))
    measures = rules['frame_measures']
    module = measures.__globals__
    real = module['subprocess']
    video = d / 'v.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=32x18:r=25', '-frames:v', '10', '-c:v', 'ffv1', video)
    display = rules['probe_display_frames'](str(video))

    def tampered(change):
        class TamperedPopen(real.Popen):
            def __init__(self, cmd, *args, cwd=None, **kwargs):
                super().__init__(cmd, *args, cwd=cwd, **kwargs)
                self.measurement_dir = Path(cwd) if cmd[0] == 'ffmpeg' and cwd else None

            def communicate(self, *args, **kwargs):
                result = super().communicate(*args, **kwargs)
                if self.measurement_dir is not None:
                    change(self.measurement_dir)
                return result

        return TamperedPopen

    def shift(name):
        def change(work):
            path = work / name
            if path.exists():
                path.write_text(re.sub(r'^(frame:5\s+pts:)(\d+)', lambda m: m[1] + str(int(m[2]) + 1), path.read_text(), flags=re.M))
        return change

    def drop_row(work):
        path = work / 'yavg.txt'
        if path.exists():
            lines = path.read_text().splitlines(keepends=True)
            path.write_text(''.join(lines[:-2]))
    for label, change in (('yavg pts', shift('yavg.txt')), ('scene pts', shift('scene.txt')), ('yavg row', drop_row)):
        with patch.object(real, 'Popen', tampered(change)):
            try:
                measures(str(video), display)
            except rules['VideoError'] as exc:
                assert 'frame' in str(exc), (label, exc)
            else:
                raise AssertionError(f'{label}: a changed log was accepted')
    scores, yavg = measures(str(video), display)
    assert len(scores) == len(yavg) == 10, (scores, yavg)


def flash_refuses_nan_rise(scripts, d):
    # r20261129e Low: cuts.py refused --rise nan with exit 2 while flash.py printed "short brightness flashes 0" and exited 0.
    video = d / 'v.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'color=black:s=16x16:r=25', '-frames:v', '8', '-vf',
           "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='eq(n,2)'", '-c:v', 'ffv1', video)
    for name in ('flash.py', 'cuts.py'):
        r = tool(scripts, name, d, '--video', video, '--rise', 'nan')
        assert r.returncode == 2 and '--rise' in r.stderr and r.stdout == '', (name, r.returncode, r.stdout[-200:], r.stderr[-200:])
    r = tool(scripts, 'flash.py', d, '--video', video)
    assert r.returncode == 0 and 'short brightness flashes 1' in r.stdout, r.stdout


def fix_exit_code_in_documents(scripts, d):
    # Matroska's millisecond ticks cannot represent a 1200 fps grid without equal timestamps.
    late = d / 'late.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x36:r=25', '-frames:v', '25', '-c:v', 'ffv1', '-output_ts_offset', '1', late)
    r = tool(scripts, 'timecheck.py', late, '--fix', d / 'copy.mkv', '--fps', '1200')
    assert r.returncode == 2 and 'the copy did not pass' in r.stderr, (r.returncode, r.stdout[-300:], r.stderr[-300:])
    ref = (scripts.parent / 'reference.md').read_text(encoding='utf-8')
    skill = (scripts.parent / 'SKILL.md').read_text(encoding='utf-8')
    for name, text in (('reference.md', ref), ('SKILL.md', skill)):
        assert not re.search(r'3 when the copy|second exit 3', text), f'{name} still gives exit 3 for a failed copy'
    assert re.search(r'2 for a read or fix error, including a `--fix` copy that fails its check', ref), 'reference.md: exit 2 for a failed copy'
    assert re.search(r'Exit 2 \(an error, including a `--fix` copy that fails its check\)', skill), 'SKILL.md: exit 2 for a failed copy'


OLD_WORDS = re.compile(r'upstream|coarser time base|display gaps?\b|gap budget|tick margin|timeline_why|_lattice_why|exact rescale|'
                       r'unsure gap|coefficient of variation|variation coefficient above', re.I)


def old_rule_words_gone(scripts, d):
    # The documents, docstrings, help and messages describe the verdict of timeline_verdict; the words of the removed rule (time base
    # recovery, gap budget, tick margin, interval variation limit) are gone from the scripts and documents.
    root = scripts.parent
    found = []
    for path in [*root.glob('*.md'), *(root / 'scripts').glob('*.py'), root / 'tests' / 'README.md']:
        for k, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if OLD_WORDS.search(line):
                found.append(f'{path.relative_to(root)}:{k}')
    assert not found, found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scripts', type=Path)
    args = parser.parse_args()
    cases = (dropped_and_clean_same_verdict, lossless_remux_passes, one_drop_requires_a_grid_that_keeps_all_frames, unreported_end_is_reported,
             odd_dimensions_survive_fix, fix_keeps_astra_dark_span, fix_keeps_astra_flash, fix_keeps_picture_samples,
             fix_output_name_and_crf, fix_rejects_unsupported_format, undecided_stops_all_three,
             video_named_like_a_report, normalise_block_stops_on_rename, measures_every_pixel_format, no_decoded_frame_exits_2,
             real_measurement_checks_rows, flash_refuses_nan_rise, fix_exit_code_in_documents, old_rule_words_gone)
    if sys.platform == 'win32':
        cases += (windows_measurement_inherits_no_crash_dialog, windows_measurement_starts_do_not_overlap,
                  windows_measurement_restores_mode_on_start_exception)
    failed = 0
    for case in cases:
        with tempfile.TemporaryDirectory(prefix='vb-r1129e-') as temp:
            try:
                case(args.scripts.resolve(), Path(temp))
            except Exception as exc:
                failed += 1
                print(f'FAIL {case.__name__}: {str(exc)[:1200]}', flush=True)
            else:
                print(f'PASS {case.__name__}', flush=True)
    print(f'SUMMARY {len(cases) - failed} pass {failed} fail')
    return int(bool(failed))


if __name__ == '__main__':
    raise SystemExit(main())
