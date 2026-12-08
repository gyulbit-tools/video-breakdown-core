"""CFR correspondence, publication and documented workflow regressions."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import traceback
from unittest.mock import patch


shared = runpy.run_path(str(Path(__file__).with_name('test_r20261129e_regressions.py')))
ffmpeg, run, tool = (shared[key] for key in ('ffmpeg', 'run', 'tool'))
PY = shared['PY']


def frames(video, entries):
    result = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_frames',
                  '-show_entries', f'frame={entries}', '-of', 'json', video])
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)['frames']


def hashes(video):
    result = run(['ffmpeg', '-v', 'error', '-noautorotate', '-i', video, '-map', '0:V:0',
                  '-fps_mode', 'passthrough', '-f', 'framemd5', '-'])
    assert result.returncode == 0, result.stderr
    return [line.rsplit(',', 1)[1].strip() for line in result.stdout.splitlines() if not line.startswith('#')]


def brightness(video):
    result = run(['ffmpeg', '-v', 'error', '-i', video, '-map', '0:V:0', '-vf',
                  'extractplanes=y,format=gray,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-',
                  '-an', '-f', 'null', '-'])
    assert result.returncode == 0, result.stderr
    return [float(x) for x in re.findall(r'lavfi.signalstats.YAVG=(\S+)', result.stdout)]


def fix(scripts, source, output, fps='25'):
    return tool(scripts, 'timecheck.py', source, '--fix', output, '--fps', fps)


def rejected(result, final, reason, previous=None):
    assert result.returncode == 2 and reason in result.stdout + result.stderr, (
        result.returncode, result.stdout[-600:], result.stderr[-500:])
    if previous is None:
        assert not final.exists(), (final.name, final.stat().st_size)
    else:
        assert final.read_bytes() == previous, 'existing output bytes changed'
    assert 'OK: the copy passes' not in result.stdout
    assert not re.search(r'^copy .*fps constant', result.stdout, re.M), 'printed a success fps for a failed copy'
    assert not list(final.parent.glob('.timecheck-*.mkv'))


def transport_piece(path, pattern, size, count, start=0, tags=(), pix_fmt='yuv420p', bitstream_filter=None):
    separator = ':' if '=' in pattern else '='
    options = dict(zip(tags[::2], tags[1::2]))
    metadata = (['-vf', f"setparams=range={options.get('-color_range', 'tv')}"
                 f":colorspace={options['-colorspace']}:color_trc={options['-color_trc']}"
                 f":color_primaries={options['-color_primaries']}"] if options else [])
    if bitstream_filter:
        metadata += ['-bsf:v', bitstream_filter]
    ffmpeg('-f', 'lavfi', '-i', f'{pattern}{separator}s={size}:r=25', '-frames:v', str(count),
           '-c:v', 'libx264', '-bf', '0', '-pix_fmt', pix_fmt, *metadata,
           '-muxdelay', '0', '-output_ts_offset', str(start), '-f', 'mpegts', path)


def switched(scripts, directory, kind):
    segments = [directory / name for name in ('before.ts', 'after.ts')]
    first = ('-colorspace', 'bt709', '-color_trc', 'bt709', '-color_primaries', 'bt709')
    second = {
        'matrix': ('-colorspace', 'smpte170m', *first[2:]),
        'dimensions': first, 'stable': first, 'format': first,
        'hdr': ('-colorspace', 'bt709', '-color_trc', 'smpte2084', '-color_primaries', 'bt2020'),
        'primaries': (*first[:4], '-color_primaries', 'bt2020'),
        'transfer': ('-colorspace', 'bt709', '-color_trc', 'smpte2084', '-color_primaries', 'bt709'),
        'range': ('-color_range', 'pc', *first),
        'unknown': (),
    }[kind]
    first_count, second_count = (31, 6) if kind == 'hdr' else (10, 10)
    transport_piece(segments[0], 'testsrc2', '32x24', first_count, tags=first)
    # An explicit unspecified colour description keeps the decoder from
    # inheriting the first segment's VUI in the unknown-properties fixture.
    unknown = ('h264_metadata=colour_primaries=2:transfer_characteristics=2:matrix_coefficients=2'
               if kind == 'unknown' else None)
    transport_piece(segments[1], 'testsrc2', '24x32' if kind == 'dimensions' else '32x24',
                    second_count, tags=second, start=first_count / 25 + (0.12 if kind == 'hdr' else 0),
                    pix_fmt='yuv444p' if kind == 'format' else 'yuv420p', bitstream_filter=unknown)
    joined = directory / 'joined.ts'
    joined.write_bytes(b''.join(segment.read_bytes() for segment in segments))
    source, final = directory / 'source.mkv', directory / 'final.mkv'
    ffmpeg('-i', joined, '-map', '0:V:0', '-c', 'copy', '-output_ts_offset', '1', source)
    attrs = frames(source, 'width,height,pix_fmt,color_range,color_space,color_transfer,color_primaries')
    for row in attrs:
        row.pop('side_data_list', None)
    assert len(attrs) == first_count + second_count, len(attrs)
    result = fix(scripts, source, final)
    if kind == 'stable':
        assert result.returncode == 0 and hashes(source) == hashes(final), result.stderr
    else:
        assert all(properties == attrs[0] for properties in attrs[:first_count]), (kind, attrs[:first_count])
        assert all(properties == attrs[-1] for properties in attrs[first_count:]), (kind, attrs[first_count:])
        assert attrs[0] != attrs[-1], (kind, attrs[0], attrs[-1])
        if result.returncode == 0:
            print(f'Observed faulty {kind} copy: {len(frames(final, "pts"))} frames, exit 0', flush=True)
        rejected(result, final, 'changes at source frame')


def transport_resolution_149(scripts, directory):
    pieces = [directory / f'{i}.ts' for i in range(3)]
    for path, colour, size, count, start in zip(pieces, ('black', 'white', 'black'),
                                              ('64x48', '48x32', '64x48'), (150, 6, 6), (1, 7.12, 7.36)):
        transport_piece(path, f'color=c={colour}', size, count, start)
    video, final = directory / 'resolution.ts', directory / 'final.mkv'
    video.write_bytes(b''.join(piece.read_bytes() for piece in pieces))
    pts = [int(row['pts']) for row in frames(video, 'pts')]
    assert len(pts) == 162 and pts[150] - pts[149] == 14400, pts[149:151]
    result = fix(scripts, video, final)
    if final.exists() and result.returncode == 0:
        values = brightness(final)
        print(f'Observed faulty TS output: {len(values)} frames, YAVG {sorted(set(values))}', flush=True)
    rejected(result, final, 'changes at source frame')


def late_video(path, rate='25', count=20):
    ffmpeg('-f', 'lavfi', '-i', f'testsrc2=s=64x48:r={rate}', '-frames:v', str(count),
           '-c:v', 'libx264' if path.suffix == '.mp4' else 'ffv1', '-pix_fmt', 'yuv420p',
           '-output_ts_offset', '1', path)


def rotation(scripts, directory, degrees):
    plain = directory / 'plain.mp4'
    late_video(plain)
    video, final = directory / 'rotated.mp4', directory / 'final.mkv'
    ffmpeg('-display_rotation', str(degrees), '-copyts', '-i', plain, '-map', '0',
           '-c', 'copy', '-avoid_negative_ts', 'disabled', video)
    result = fix(scripts, video, final)
    if result.returncode == 0:
        print(f'Observed rotation {degrees}: source/copy stored pixels equal {hashes(video) == hashes(final)}')
    rejected(result, final, 'display transform')


def frame_display_matrix(scripts, directory):
    source, final = directory / 'source.mp4', directory / 'final.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '6', '-c:v', 'libx264', '-bf', '0',
           '-bsf:v', 'h264_metadata=display_orientation=insert:rotate=45', '-output_ts_offset', '1', source)
    attributes = frames(source, 'pts:frame_side_data=side_data_type')
    assert any('displaymatrix' in side.get('side_data_type', '').lower().replace(' ', '')
               for frame in attributes for side in frame.get('side_data_list', [])), attributes
    rejected(fix(scripts, source, final), final, 'source frame 0 has a display transform')


def held_source(directory):
    # The luma values identify each input frame, including the repeated pair.
    raw = directory / 'source.gray'
    raw.write_bytes(b''.join(bytes([value]) * (20 * 22) for value in (16, 32, 32, 64, 90, 130)))
    video = directory / 'held.mkv'
    ffmpeg('-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '20x22', '-r', '25', '-i', raw,
           '-c:v', 'ffv1', '-color_range', 'pc', '-enc_time_base', '1/1000',
           '-bsf:v', r'setts=ts=PTS+120*gte(N\,4):duration=DURATION+80*eq(N\,5)', video)
    return video


def independent_holds(scripts, directory):
    video, final = held_source(directory), directory / 'final.mkv'
    pts = frames(video, 'pts,duration')
    assert [row['pts'] for row in pts] == [0, 40, 80, 120, 280, 320] and pts[-1]['duration'] == 120, pts
    result = fix(scripts, video, final)
    assert result.returncode == 0, (result.stdout, result.stderr)
    expected = [0, 1, 2, 3, 3, 3, 3, 4, 5, 5, 5]
    source_hashes = hashes(video)
    assert hashes(final) == [source_hashes[i] for i in expected]
    assert brightness(final) == [16, 32, 32, 64, 64, 64, 64, 90, 130, 130, 130]
    assert [row['pts'] for row in frames(final, 'pts')] == list(range(0, 440, 40))


def low_rate(scripts, directory):
    video, final = held_source(directory), directory / 'final.mkv'
    rejected(fix(scripts, video, final, '12'), final, 'would drop source frame')


def grid_contract(scripts, directory):
    main = runpy.run_path(str(scripts / 'timecheck.py'))
    assert 'correspondence_plan' in main, 'no independent correspondence plan'
    plan = main['correspondence_plan']
    display = main['rules'].DisplayFrames
    tick = Fraction(1, 1000)

    def grid(pts, last, rate):
        spans = plan(display(Fraction(25), tick, pts, last), Fraction(rate))
        return [i for i, span in enumerate(spans) for _ in span]

    assert grid((100, 140, 180, 301), 79, 25) == [0, 1, 2, 2, 2, 3, 3]
    assert grid((100, 117, 133), 17, '60000/1001') == [0, 1, 2]
    assert grid((100,), None, 25) == [0]
    for pts, length, match in [((0, 0, 40), 40, 'share a PTS'),
                               ((0, 60), 40, 'halfway'), ((0, 40), 60, 'halfway'),
                               ((0, 40), None, 'last display duration'),
                               ((0, 10, 80), 40, 'would drop source frame')]:
        try:
            grid(pts, length, 25)
        except main['rules'].VideoError as exc:
            assert match in str(exc), str(exc)
        else:
            raise AssertionError(f'accepted {pts}, last duration {length}')


def retries(scripts, directory, paletted):
    video, final = directory / 'source.mkv', directory / 'final.mkv'
    late_video(video)
    requested = final.with_suffix('.mp4')
    if paletted:
        palette = directory / 'palette.mov'
        ffmpeg('-f', 'lavfi', '-i', 'testsrc=s=20x22:r=25,format=pal8', '-frames:v', '6',
               '-c:v', 'png', '-output_ts_offset', '1', palette)
        rejected(fix(scripts, palette, requested), final, 'source pixel format pal8')
    else:
        rejected(fix(scripts, video, requested, '1200'), final, 'the copy did not pass')
    result = fix(scripts, video, requested)
    assert result.returncode == 0 and final.exists(), (result.stdout, result.stderr)


def explicit_preserves(scripts, directory, paletted):
    video, final = directory / 'source.mkv', directory / 'final.mkv'
    late_video(video)
    previous = b'existing user output'
    if paletted:
        palette = directory / 'palette.mov'
        ffmpeg('-f', 'lavfi', '-i', 'testsrc=s=20x22:r=25,format=pal8', '-frames:v', '6',
               '-c:v', 'png', '-output_ts_offset', '1', palette)
        rejected(fix(scripts, palette, final), final, 'source pixel format pal8')
    else:
        rejected(fix(scripts, video, final, '1200'), final, 'the copy did not pass')
    final.write_bytes(previous)
    rejected(fix(scripts, video, final), final, 'unused .mkv output', previous)
    fresh = directory / 'fresh.mkv'
    result = fix(scripts, video, fresh)
    assert result.returncode == 0 and hashes(fresh) == hashes(video), (result.stdout, result.stderr)


def injected_publication(scripts, directory, kind):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    module = main.__globals__
    assert 'publish_copy' in module, 'no separate publication step'
    publish = module['publish_copy']
    source, final = directory / 'source.mkv', directory / 'final.mkv'
    late_video(source)
    previous = b'existing user output'
    def fault(temp, out):
        assert temp.is_file() and temp != out
        if kind == 'collision':
            out.write_bytes(previous)
        elif kind == 'interrupt':
            raise KeyboardInterrupt
        elif kind == 'alias':
            os.link(source, out)
        else:
            raise OSError('injected publication failure')
        publish(temp, out)

    requested = final.with_suffix('.mp4') if kind == 'collision' else final
    original = source.read_bytes()
    with patch.dict(module, publish_copy=fault):
        output = failed_fix_in_process(main, source, requested, '25')
    expected = {'collision': 'unused .mkv output', 'interrupt': 'interrupted',
                'alias': 'unused .mkv output', 'failure': 'injected publication failure'}
    assert expected[kind] in output, output
    assert source.read_bytes() == original
    if kind in ('alias', 'collision'):
        assert final.read_bytes() == (original if kind == 'alias' else previous)
    else:
        assert not final.exists()
    assert not list(directory.glob('.timecheck-*.mkv'))


def failed_fix_in_process(main, source, final, fps):
    output = io.StringIO()
    with patch.object(main.__globals__['sys'], 'argv',
                      ['timecheck.py', str(source), '--fix', str(final), '--fps', fps]), \
            redirect_stdout(output), redirect_stderr(output):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2, output.getvalue()
        else:
            raise AssertionError('fix did not exit 2')
    assert 'OK: the copy passes' not in output.getvalue(), output.getvalue()
    return output.getvalue()


def cleanup_failure(scripts, directory):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    assert 'publish_copy' in main.__globals__, 'no verified publication step'
    source, final = directory / 'source.mkv', directory / 'final.mkv'
    late_video(source)
    unlink = Path.unlink

    def fault(path, *args, **kwargs):
        if path.parent == directory and path.name.startswith('.timecheck-'):
            raise PermissionError('injected cleanup failure')
        return unlink(path, *args, **kwargs)

    with patch.object(Path, 'unlink', fault):
        output = failed_fix_in_process(main, source, final, '1200')
    assert not final.exists()
    residual, = directory.glob('.timecheck-*.mkv')
    assert str(residual) in output and 'injected cleanup failure' in output and 'the copy did not pass' in output, output


def rejects_wrong_slot(scripts, directory):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    module = main.__globals__
    assert 'encode_copy' in module, 'no temporary encode step'
    source, final = directory / 'source.mkv', directory / 'final.mkv'
    late_video(source)

    def wrong_frames(cmd, temp, preserve_unknown_range):
        ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-vf', 'negate', '-frames:v', '20',
               '-c:v', 'ffv1', '-pix_fmt', 'yuv420p', temp)
        return 0, ''

    with patch.dict(module, encode_copy=wrong_frames):
        output = failed_fix_in_process(main, source, final, '25')
    assert 'does not match source frame' in output, output
    assert not final.exists() and not list(directory.glob('.timecheck-*.mkv'))


def keeps_unreported_range(scripts, directory):
    source, final = directory / 'source.mp4', directory / 'final.mkv'
    late_video(source)
    original = frames(source, 'color_range')
    assert all(row.get('color_range') in (None, 'unknown') for row in original), original
    result = fix(scripts, source, final)
    assert result.returncode == 0, (result.stdout, result.stderr)
    copy = frames(final, 'color_range')
    assert all(row.get('color_range') in (None, 'unknown') for row in copy), sorted({row.get('color_range') for row in copy})
    assert hashes(source) == hashes(final) and brightness(source) == brightness(final)


def logged_rate(scripts, directory, fps):
    video, final = directory / 'source.mkv', directory / 'final.mkv'
    late_video(video, count=20)
    result = fix(scripts, video, final, fps)
    assert result.returncode == 0 and final.exists(), (result.stdout, result.stderr)
    match = re.search(r'^copy .+: (\S+)fps constant', result.stdout, re.M)
    assert match, result.stdout
    measured = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0',
                    '-show_entries', 'stream=avg_frame_rate', '-of', 'csv=p=0', final])
    assert Fraction(match[1]) == Fraction(measured.stdout.strip()), (match[1], measured.stdout)
    assert match.start() > result.stdout.index('checking the copy again'), result.stdout
    assert 'OK: the copy passes' in result.stdout


def clip_block(scripts, start, end):
    reference = (scripts.parent / 'reference.md').read_text(encoding='utf-8')
    heading = '## Extract a clip'
    if heading in reference:
        section = reference.split(heading, 1)[1]
        block = re.search(r'\x60\x60\x60powershell\n(.*?)\x60\x60\x60', section, re.S)[1]
    else:
        # The earlier instructions are prose, so execute their commands and stated branches.
        skill = (scripts.parent / 'SKILL.md').read_text(encoding='utf-8')
        block = re.search(r'ffmpeg -ss <start> -to <end>[^\x60]+', skill)[0] + '\n'
        block += (
            '& $py -I "$sk\\timecheck.py" "clip.mp4"\n'
            '$clip = "clip.mp4"\n'
            'if ($LASTEXITCODE -eq 3) {\n'
            '  & $py -I "$sk\\timecheck.py" "clip.mp4" --fix "clip.mkv"\n'
            '  $clip = "clip.mkv"\n'
            '}\n'
            'if ($LASTEXITCODE -ne 0) { throw "clip check failed" }\n'
            '$video = $clip\n'
        )
    return block.replace('<start>', start).replace('<end>', end)


def clip_documentation(scripts, directory, mode):
    source, stale = (directory / name for name in ('source video.mp4', 'clip.mp4'))
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25:d=1', '-c:v', 'libx264', stale)
    old = stale.read_bytes()
    stale_fixed = stale.with_suffix('.mkv')
    stale_fixed.write_bytes(b'old normalized clip')
    if mode != 'fail':
        # With a delayed picture, the real extraction keeps a nonzero start and
        # the documented timecheck first returns 3 and then publishes a copy.
        ffmpeg('-itsoffset', '1', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25:d=2',
               '-f', 'lavfi', '-i', 'sine=d=2', '-map', '0:v', '-map', '1:a',
               '-c:v', 'libx264', '-c:a', 'aac', source)
    block = clip_block(scripts, '0', '2')
    wrapper = directory / 'python with spaces.cmd'
    wrapper.write_text(f'@"{PY}" -B %*\n', encoding='utf-8')
    script = directory / 'clip-workflow.ps1'
    script.write_text(
        f"$py = '{wrapper}'\n$sk = '{scripts}'\nSet-Location -LiteralPath '{directory}'\n"
        f"$video = '{source}'\n$original = $video\n"
        "try {\n"
        f"{block}\n"
        '  Write-Output "CHOSEN=$video"\n'
        "} catch {\n"
        '  Write-Output "STOP=$($_.Exception.Message)"\n'
        '  if ($video -ne $original) { exit 91 }\n'
        '  exit 17\n'
        "}\n",
        encoding='utf-8-sig',
    )
    result = run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script])
    assert stale.read_bytes() == old and stale_fixed.read_bytes() == b'old normalized clip'
    if mode == 'fail':
        assert result.returncode == 17 and 'STOP=Clip extraction failed' in result.stdout, (
            result.returncode, result.stdout, result.stderr[-500:])
        assert 'CHOSEN=' not in result.stdout and 'OK: the display timeline' not in result.stdout
    else:
        assert result.returncode == 0, (result.stdout, result.stderr[-500:])
        picked = re.search(r'^CHOSEN=(.+)$', result.stdout, re.M)[1]
        normalized = directory / picked
        assert normalized.suffix == '.mkv' and normalized != stale.with_suffix('.mkv')
        clip, = list(directory.glob('clip-*.mp4'))
        checked_clip = run([PY, '-I', '-B', '-X', 'utf8', scripts / 'timecheck.py', clip])
        checked_copy = run([PY, '-I', '-B', '-X', 'utf8', scripts / 'timecheck.py', normalized])
        assert checked_clip.returncode == 3 and checked_copy.returncode == 0, (checked_clip, checked_copy)
        assert normalized.with_suffix('.mp4') == clip and 'OK: the copy passes' in result.stdout


def docs_workflow(scripts, directory, mode):
    late = mode != 'direct'
    reference = (scripts.parent / 'reference.md').read_text(encoding='utf-8')
    block = shared['reference_block'](scripts)
    shot_lines = re.search(r'\x60\x60\x60powershell\n(.*?)\x60\x60\x60', reference.split('## Text-heavy videos:', 1)[1], re.S)[1]
    capture = next(line for line in reference.splitlines() if line.startswith('cmd /c') and 'darktrans.py' in line)
    brightness_line = next(line.split('\x60')[1] for line in reference.splitlines() if line.startswith('- Brightness:'))
    work = directory / 'work with spaces'
    work.mkdir()
    source = work / 'src.mp4'
    if late:
        late_video(source)
    else:
        ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '20', '-c:v', 'libx264', source)
    extract = clip_block(scripts, '0.04', '0.64') + '\n' if mode == 'clip' else ''
    # A wrapper supplies -B both to direct PowerShell calls and to the documented cmd.exe capture.
    wrapper = directory / 'python with spaces.cmd'
    wrapper.write_text(f'@"{PY}" -B %*\n', encoding='utf-8')
    script = directory / 'workflow.ps1'
    commands = (f"$py = '{wrapper}'\n$sk = '{scripts}'\nSet-Location -LiteralPath '{work}'\n"
                f"{block}\n{extract}$video = (Resolve-Path -LiteralPath $video).Path\n"
                '& $py -I "$sk\\cuts.py" "." --video "$video"\nif ($LASTEXITCODE) { exit 71 }\n'
                f"{brightness_line}\nif ($LASTEXITCODE) {{ exit 72 }}\n"
                f"{capture.replace('<W>', str(work))}\n"
                '$dark = $LASTEXITCODE\n'
                'if ($dark) { Get-Content darktrans.txt; & $py -I "$sk\\darktrans.py" "." --video "$video" }\n'
                + '\n'.join(f"{line.replace('<W>', str(work))}\n$shot{index} = $LASTEXITCODE"
                            for index, line in enumerate(shot_lines.splitlines()))
                + '\nWrite-Output "Downstream exits: $dark/$shot0/$shot1"\nexit ($dark + $shot0 + $shot1)\n')
    script.write_text(commands, encoding='utf-8-sig')
    r = run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script])
    assert r.returncode == 0, (r.returncode, r.stdout[-800:], r.stderr[-800:])
    assert (work / 'shotlist_0.2.csv').is_file() and (work / 'cutclass_0.12.csv').is_file()
    assert (work / ('src.mkv' if late else 'src.mp4')).is_file()
    assert 'Downstream exits: 0/0/0' in r.stdout
    assert len(re.findall(r'^frame:', (work / 'yavg.txt').read_text(), re.M)) == (15 if mode == 'clip' else 20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scripts', type=Path)
    parser.add_argument('case', nargs='*', help='run only the named cases')
    args = parser.parse_args()
    cases = [('transport_resolution_149', transport_resolution_149, ()),
             *((f'switched_{kind}', switched, (kind,)) for kind in
               ('matrix', 'dimensions', 'primaries', 'transfer', 'hdr', 'range', 'format', 'unknown', 'stable')),
             *((f'rotation_{angle}', rotation, (angle,)) for angle in (45, 90, 180)),
             ('frame_display_matrix', frame_display_matrix, ()),
             ('independent_holds', independent_holds, ()), ('low_rate', low_rate, ()), ('grid_contract', grid_contract, ()),
             ('retry_1200', retries, (False,)), ('retry_pal8', retries, (True,)),
             ('explicit_1200', explicit_preserves, (False,)), ('explicit_pal8', explicit_preserves, (True,)),
             *((f'publication_{kind}', injected_publication, (kind,)) for kind in ('collision', 'interrupt', 'alias', 'failure')),
             ('cleanup_failure', cleanup_failure, ()), ('wrong_slot', rejects_wrong_slot, ()),
             ('unreported_range', keeps_unreported_range, ()),
             ('rate_extreme_fraction', logged_rate, ('999999999999/40000000003',)),
             ('rate_ntsc_fraction', logged_rate, ('60000/1001',)),
             *((f'docs_{mode}', docs_workflow, (mode,)) for mode in ('normalized', 'direct', 'clip')),
             *((f'clip_doc_{mode}', clip_documentation, (mode,)) for mode in ('fail', 'normalize'))]
    failed = passed = 0
    for name, case, extra in cases:
        if args.case and name not in args.case:
            continue
        with tempfile.TemporaryDirectory(prefix='vb-r9-') as temp:
            try:
                case(args.scripts.resolve(), Path(temp), *extra)
            except Exception:
                failed += 1
                print(f'FAIL {name}: {traceback.format_exc().strip().splitlines()[-1]}', flush=True)
            else:
                passed += 1
                print(f'PASS {name}', flush=True)
    print(f'SUMMARY {passed} pass {failed} fail')
    return int(bool(failed) or not passed)


if __name__ == '__main__':
    raise SystemExit(main())

