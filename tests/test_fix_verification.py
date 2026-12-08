"""Regressions for frame metadata, encoder correspondence and the publication boundary."""
import argparse
import builtins
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from fractions import Fraction
import io
import json
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import sys
import tempfile
import traceback
from unittest.mock import patch
from PIL import Image, ImageCms

r9 = runpy.run_path(str(Path(__file__).with_name('test_r9_regressions.py')))
ffmpeg, run, fix, rejected, frames, hashes, late_video = (
    r9[key] for key in ('ffmpeg', 'run', 'fix', 'rejected', 'frames', 'hashes', 'late_video'))
PY = r9['PY']


def alpha_fixture_hashes(path, decoder=None, *, alpha_only=False):
    options = ['-c:V:0', decoder] if decoder else []
    planes = ['-vf', 'alphaextract'] if alpha_only else ['-pix_fmt', '+yuva420p']
    decoded = run(['ffmpeg', '-v', 'error', *options, '-i', path, '-map', '0:V:0',
                   '-fps_mode', 'passthrough', *planes, '-f', 'framehash', '-hash', 'sha256', '-'])
    assert decoded.returncode == 0, decoded.stderr
    return [line.rsplit(',', 1)[-1].strip() for line in decoded.stdout.splitlines() if not line.startswith('#')]


def alpha(scripts, directory, mode):
    source, final = directory / 'alpha.webm', directory / 'fixed.mkv'
    decoder = 'libvpx' if mode == 'vp8' else 'libvpx-vp9'
    metadata = ['-metadata:s:v', 'alpha_mode=0'] if mode == 'zero' else []
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '6',
           '-vf', "format=yuva420p,geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a=63+X+Y",
           '-c:v', decoder, '-auto-alt-ref', '0', *metadata, '-output_ts_offset', '1', source)
    if mode == 'untagged':
        remux = directory / 'untagged.webm'
        ffmpeg('-copyts', '-i', source, '-c', 'copy', '-map_metadata', '-1', remux)
        source = remux
        packets = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_packets',
                       '-show_entries', 'packet_side_data=side_data_type', '-of', 'json', source])
        assert 'Matroska BlockAdditional' in packets.stdout, packets.stdout
    elif mode == 'tracks':
        multitrack = directory / 'two-video-tracks.mkv'
        ffmpeg('-copyts', '-i', source, '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25:d=0.24',
               '-map', '0:v:0', '-map', '1:v:0', '-c:v:0', 'copy', '-c:v:1', 'libx264', multitrack)
        source = multitrack
    elif mode == 'native':
        native = directory / 'alpha-ffv1.mkv'
        ffmpeg('-c:v', decoder, '-i', source, '-c:v', 'ffv1', '-pix_fmt', '+yuva420p',
               '-metadata:s:v', 'ALPHA_MODE=1', '-output_ts_offset', '1', native)
        source, decoder = native, None
    data = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_entries',
                'stream=pix_fmt:stream_tags=alpha_mode', '-of', 'json', source])
    stream, = json.loads(data.stdout)['streams']
    tags = {key.lower(): value for key, value in stream.get('tags', {}).items()}
    expected_tag = {'untagged': None, 'zero': '0'}.get(mode, '1')
    assert tags.get('alpha_mode') == expected_tag, stream
    expected = alpha_fixture_hashes(source, decoder, alpha_only=True)
    assert len(expected) == 6, expected
    result = fix(scripts, source, final)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert {row['pix_fmt'] for row in frames(final, 'pix_fmt')} == {'yuva420p'}
    assert alpha_fixture_hashes(final, alpha_only=True) == expected
    assert alpha_fixture_hashes(final) == alpha_fixture_hashes(source, decoder)


def afd(scripts, directory):
    encoded, marked = (directory / f'{name}.h264' for name in ('plain', 'afd'))
    source, final = directory / 'source.mp4', directory / 'fixed.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '5',
           '-c:v', 'libx264', '-bf', '0', '-x264-params', 'aud=1', encoded)
    # Place an ITU-T T.35 registered DTG1 SEI with active_format_flag and AFD=10 after each AUD.
    sei = bytes.fromhex('00000106 0409 b50031 44544731 40fa 80')
    stream, count = re.subn(rb'\x00\x00\x00\x01\x09.', lambda hit: hit[0] + sei, encoded.read_bytes())
    assert count == 5, count
    marked.write_bytes(stream)
    ffmpeg('-fflags', '+genpts', '-framerate', '25', '-i', marked, '-c:v', 'copy',
           '-output_ts_offset', '1', source)
    rows = frames(source, 'pts:frame_side_data')
    assert len(rows) == 5
    for row in rows:
        assert any(side.get('side_data_type') == 'Active format description' and side.get('active_format') == 10
                   for side in row.get('side_data_list', [])), row
    rejected(fix(scripts, source, final), final, 'Active format description')


def switched_metadata(scripts, directory, kind):
    pieces = [directory / name for name in ('first.ts', 'second.ts')]
    for i, segment in enumerate(pieces):
        if kind == 'chroma':
            opts = ['-c:v', 'libx264', '-bf', '0', '-bsf:v', f'h264_metadata=chroma_sample_loc_type={i * 2}']
        else:
            max_cll = (4000 if i and kind == 'maxcll' else 1000)
            peak = (4000 if i and kind == 'mastering' else 1000)
            master = f'G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L({peak * 10000},1)'
            opts = ['-c:v', 'libx265', '-pix_fmt', 'yuv420p10le',
                    '-color_primaries', 'bt2020', '-colorspace', 'bt2020nc', '-color_trc', 'smpte2084',
                    '-x265-params', f'pools=1:frame-threads=1:bframes=0:repeat-headers=1:'
                                    f'master-display={master}:max-cll={max_cll},400']
        ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '5',
               *opts, '-output_ts_offset', str(i / 5), segment)
    joined = directory / 'joined.ts'
    joined.write_bytes(b''.join(part.read_bytes() for part in pieces))
    source, final = directory / 'source.mkv', directory / 'fixed.mkv'
    ffmpeg('-i', joined, '-map', '0:V:0', '-c', 'copy', '-output_ts_offset', '1', source)
    rows = frames(source, 'pts,chroma_location:frame_side_data')
    assert len(rows) == 10 and [row['pts'] for row in rows] == list(range(1000, 1400, 40)), rows
    if kind == 'chroma':
        assert [row.get('chroma_location') for row in rows] == ['left'] * 5 + ['topleft'] * 5, rows
        field = 'chroma_location'
    else:
        field, scale = ('max_content', int) if kind == 'maxcll' else ('max_luminance', Fraction)
        values = [next(scale(side[field]) for side in row['side_data_list'] if field in side) for row in rows]
        assert values == [1000] * 5 + [4000] * 5, values
    result = fix(scripts, source, final)
    rejected(result, final, field)
    if kind != 'chroma':
        reason = next(line for line in (result.stdout + result.stderr).splitlines() if 'side_data_list changed' in line)
        assert 'copy frame 5, source frame 5' in reason and ('4000' in reason and '1000' in reason), reason
        print(f'{kind} reason: {reason}', flush=True)


def numeric_metadata(scripts, directory):
    equal = runpy.run_path(str(scripts / 'timecheck.py'))['metadata_equal']
    assert equal({'frame': '34000/50000', 'side': [{'value': '1000/1'}]},
                 {'frame': '17/25', 'side': [{'value': 1000}]})
    assert equal('1/0', '1/0') and not equal('1/0', '2/0')
    assert equal('unknown', 'unknown') and not equal('unknown', 'other')
    assert not equal('1/2', '2/3') and not equal('1/2', '1/0')
    assert not equal({'value': '1/2'}, {'other': '1/2'})
    assert equal('1/-2', '-0.5') and equal('-1/-2', '1/2')
    assert equal('1' + '0' * 4300, '1e4300') and equal(10 ** 4300, '1e4300')
    assert not equal('1e1000000000', '1/2') and not equal(2 ** 64, 2 ** 64 + 1)


def stable_hdr(scripts, directory, split=False):
    source, final = directory / ('hdr.mp4' if split else 'hdr.mkv'), directory / 'fixed.mkv'
    master = 'G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '6',
           '-c:v', 'libx265', '-pix_fmt', 'yuv420p10le', '-color_primaries', 'bt2020',
           '-colorspace', 'bt2020nc', '-color_trc', 'smpte2084', '-x265-params',
           f'pools=1:frame-threads=1:bframes=0:master-display={master}:'
           + ('cll=0' if split else 'max-cll=1000,400'),
           '-output_ts_offset', '1', source)
    if split:
        add_content_light_box(source)
        before = frames(source, 'pts:frame_side_data')[0]['side_data_list']
        assert before[0]['max_content'] == 1000 and 'red_x' in before[-1], before
    result = fix(scripts, source, final)
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert hashes(final) == hashes(source)


def add_content_light_box(path):
    # Append clli to hev1 in the trailing moov, so the media offsets stay valid.
    data = bytearray(path.read_bytes())
    start, end = 0, len(data)
    parents = []
    for name in (b'moov', b'trak', b'mdia', b'minf', b'stbl', b'stsd', b'hev1'):
        while start < end:
            size = int.from_bytes(data[start:start + 4], 'big')
            assert size >= 8
            if data[start + 4:start + 8] == name:
                parents.append((start, size))
                end = start + size
                start += 16 if name == b'stsd' else 8
                break
            start += size
        else:
            raise AssertionError(f'missing MP4 box {name!r}')
    box = bytes.fromhex('0000000c 636c6c69 03e8 0190')
    data[end:end] = box
    for start, size in parents:
        data[start:start + 4] = (size + len(box)).to_bytes(4, 'big')
    path.write_bytes(data)


def hdr10_sei(first):
    # Single-window SMPTE ST 2094-40 T.35 payload with three MaxSCL values.
    fields = [(1, 8), (1, 2), (400, 27), (0, 1), (first, 17), (5000, 17),
              (7000, 17), (5000, 17), (1, 4), (50, 7), (5000, 17), (0, 10),
              (0, 1), (0, 1), (0, 1)]
    bits = ''.join(f'{value:0{size}b}' for value, size in fields)
    bits += '0' * (-len(bits) % 8)
    payload = bytes.fromhex('b5 003c 0001 04') + int(bits, 2).to_bytes(len(bits) // 8, 'big')
    rbsp = bytes((4, len(payload))) + payload + bytes.fromhex('80')
    return bytes.fromhex('000001 4e01') + re.sub(rb'\x00\x00(?=[\x00-\x03])', b'\0\0\3', rbsp)


def hdr10_plus(scripts, directory, mode):
    raw, modified = (directory / f'{name}.hevc' for name in ('plain', 'hdr'))
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '6',
           '-c:v', 'libx265', '-pix_fmt', 'yuv420p10le', '-color_primaries', 'bt2020',
           '-colorspace', 'bt2020nc', '-color_trc', 'smpte2084',
           '-x265-params', 'aud=1:bframes=0:pools=1:frame-threads=1', raw)
    project = runpy.run_path(str(scripts / 'timecheck.py'))
    sources, metadata = [], []
    for first in ((4000, 4500) if mode == 'repeated' else (4000,)):
        stream, count = re.subn(rb'\x00\x00\x00\x01\x46\x01.', lambda match: match[0] + hdr10_sei(first),
                                raw.read_bytes())
        assert count == 6
        modified.write_bytes(stream)
        source = directory / f'hdr-{first}.mkv'
        args = ['-output_ts_offset', '1'] if mode != 'already_cfr' else []
        ffmpeg('-fflags', '+genpts', '-framerate', '25', '-i', modified, '-c:v', 'copy', *args, source)
        sources.append(source)
        evidence = run(['ffprobe', '-v', 'error', '-select_streams', 'V:0', '-show_entries',
                        'frame=pts:frame_side_data', '-of', 'json', source])
        assert re.findall(r'"maxscl": "([^"]+)"', evidence.stdout)[:3] == [
            f'{first}/100000', '5000/100000', '7000/100000']
        if mode == 'repeated':
            metadata.append(project['probe'](str(source), correspondence=True)['fix_frames'][0][0]['side_data_list'])
    if mode == 'repeated':
        assert not project['metadata_equal'](*metadata), metadata
    else:
        final = directory / 'fixed.mkv'
        result = fix(scripts, sources[0], final)
        rejected(result, final, 'HDR10+ dynamic metadata is unsupported')
        assert 'normalising:' not in result.stdout, result.stdout


def icc_profile(scripts, directory, mode):
    profile = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes())
    profile.extend(bytes(3144 - len(profile)))
    profile[:4] = len(profile).to_bytes(4, 'big')
    altered = bytearray(profile)
    tags = int.from_bytes(profile[128:132], 'big')
    entry = next(i for i in range(132, 132 + tags * 12, 12) if profile[i:i + 4] == b'rXYZ')
    coord = int.from_bytes(profile[entry + 4:entry + 8], 'big')
    altered[coord + 9] ^= 1
    source, changed, final = (directory / f'{name}.mkv' for name in ('icc-source', 'icc-changed', 'fixed'))
    for path, icc, offset in [(source, profile, '1'), (changed, altered, '0')]:
        image = path.with_suffix('.png')
        Image.new('RGB', (64, 48), '#224466').save(image, icc_profile=bytes(icc))
        ffmpeg('-loop', '1', '-framerate', '25', '-i', image, '-frames:v', '6',
               '-c:v', 'png', '-output_ts_offset', offset, path)
    entries = 'pix_fmt:frame_side_data'
    source_side = frames(source, entries)[0]['side_data_list']
    assert source_side == frames(changed, entries)[0]['side_data_list'] and source_side[0]['size'] == 3144
    if mode == 'compare':
        project = runpy.run_path(str(scripts / 'timecheck.py'))
        src, cpy = (project['probe'](str(path), correspondence=True) for path in (source, changed))
        display = src['display']
        source_frames = src['fix_frames'][0]
        source_hashes = project['decoded_hashes'](source, display, source_frames[0]['pix_fmt'])
        try:
            project['validate_copy'](cpy, project['correspondence_plan'](display, Fraction(25)), Fraction(25),
                                     source_frames, source_hashes, changed)
        except project['rules'].VideoError as exc:
            assert 'ICC profile' in str(exc) and 'cannot verify' in str(exc), exc
        else:
            raise AssertionError('different ICC profiles of equal size passed')
    else:
        result = fix(scripts, source, final)
        rejected(result, final, 'cannot verify side data value for ICC profile')
        assert 'normalising:' not in result.stdout, result.stdout


def unordered_metadata(scripts, directory):
    project = runpy.run_path(str(scripts / 'timecheck.py'))
    compare = project.get('side_data_equal', project['metadata_equal'])
    first = {'side_data_type': 'Content light level metadata', 'max_content': 1, 'max_average': 0}
    second = first | {'max_content': 2}
    assert compare([first, second, first], [second, first, first])
    assert not compare([first, second, first], [second, second, first])


def encoder_drops_identical(scripts, directory):
    raw, source, final = directory / 'luma.gray', directory / 'source.mkv', directory / 'fixed.mkv'
    raw.write_bytes(b''.join(bytes([value]) * (32 * 32) for value in (16, 16, 64, 90, 130)))
    ffmpeg('-f', 'rawvideo', '-pixel_format', 'gray', '-video_size', '32x32', '-framerate', '25', '-i', raw,
           '-vf', "settb=1/1000,setpts='1000+40*N+20*eq(N,1)'", '-fps_mode', 'passthrough',
           '-enc_time_base', '1/1000', '-c:v', 'ffv1', source)
    rows = frames(source, 'pts,duration')
    assert [row['pts'] for row in rows] == [1000, 1060, 1080, 1120, 1160] and rows[-1]['duration'] == 40, rows
    values = hashes(source)
    assert values[0] == values[1] and len(set(values)) == 4, values
    rejected(fix(scripts, source, final, '999999999999/40000000003'), final, 'encoder frame 1 expected source frame 1')


def invoke_main(main, source, final, fps='25'):
    output = io.StringIO()
    with patch.object(sys, 'argv', ['timecheck.py', str(source), '--fix', str(final), '--fps', fps]), \
            redirect_stdout(output), redirect_stderr(output):
        try:
            status = main()
        except SystemExit as exc:
            status = exc.code
    return status, output.getvalue()


def shortened_or_extended_copy(scripts, directory, duration, frame_index=5):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    module = main.__globals__
    real_encode = module['encode_copy']
    source, final, edited = (directory / f'{name}.mkv' for name in ('source', 'fixed', 'edited'))
    late_video(source, count=6)
    def tamper(cmd, temp, unknown_range):
        status, log = real_encode(cmd, temp, unknown_range)
        assert status == 0, log
        ffmpeg('-i', temp, '-map', '0', '-c', 'copy', '-bsf:v',
               rf'setts=duration=if(eq(N\,{frame_index})\,{duration}\,DURATION)', edited)
        rows = frames(edited, 'pts,duration')
        assert [row['pts'] for row in rows] == list(range(0, 240, 40)), rows
        assert rows[frame_index]['duration'] == duration and hashes(edited) == hashes(temp), rows
        os.replace(edited, temp)
        return status, log

    with patch.dict(module, encode_copy=tamper):
        status, output = invoke_main(main, source, final)
    reason = (f'ends at tick {200 + duration}, expected tick 240' if frame_index == 5
              else f'copy frame {frame_index} has display duration {duration}')
    assert status == 2 and reason in output, (status, output)
    assert not final.exists() and not list(directory.glob('.timecheck-*.mkv'))


def commit_boundary(scripts, directory, fault):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    module = main.__globals__
    source, final = (directory / f'{name}.mkv' for name in ('source', 'fixed'))
    late_video(source, count=6)
    publish = module['publish_copy']

    def interrupted_after_publish(*args):
        publish(*args)
        raise KeyboardInterrupt

    def broken_success_message(*args, **kwargs):
        if args and str(args[0]).startswith('copy '):
            raise BrokenPipeError('injected closed stdout')
        builtins.print(*args, **kwargs)

    hook = (dict(publish_copy=interrupted_after_publish) if fault == 'interrupt'
            else dict(print=broken_success_message))
    with patch.dict(module, hook):
        status, output = invoke_main(main, source, final)
    assert hashes(final) == hashes(source), output
    assert status == 0 and not list(directory.glob('.timecheck-*.mkv')), (status, output)


def closed_cli_pipe(scripts, directory, when):
    source, final = (directory / f'{name}.mkv' for name in ('source', 'fixed'))
    late_video(source, count=6)
    # Synchronize at the selected print. Windows may report EINVAL for a closed pipe.
    prefix = 'START:' if when == 'before' else 'copy '
    child = '''
import builtins
from contextlib import nullcontext
import runpy
import signal
import sys

def synced_print(*args, **kwargs):
    if args and str(args[0]).startswith(PREFIX):
        builtins.print('CLOSE PIPE', file=sys.stderr, flush=True)
        assert sys.stdin.readline().strip() == 'closed'
    builtins.print(*args, **kwargs)

sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__', init_globals={'print': synced_print})
'''.replace('PREFIX', repr(prefix))
    cmd = [PY, '-I', '-B', '-X', 'utf8', '-c', child, str(scripts / 'timecheck.py'), str(source),
           '--fix', str(final), '--fps', '25']
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        assert proc.stderr.readline().strip() == b'CLOSE PIPE'
        proc.stdout.close()
        proc.stdin.write(b'closed\n')
        proc.stdin.flush()
        status = proc.wait(timeout=10)
        errors = proc.stderr.read()
    assert not list(directory.glob('.timecheck-*.mkv'))
    if when == 'before':
        assert status == 2 and not final.exists(), (status, errors)
    else:
        assert status == 0 and hashes(final) == hashes(source), (status, errors)


def cli_interrupt_after_commit(scripts, directory):
    source, final = (directory / f'{name}.mkv' for name in ('source', 'fixed'))
    late_video(source, count=6)
    child = '''
import builtins
import linecache
import runpy
import signal
import sys

sys.argv = sys.argv[1:]
armed = False

def arm_after_success(*args, **kwargs):
    global armed
    builtins.print(*args, **kwargs)
    if args and str(args[0]).startswith('OK: the copy passes'):
        armed = True

def trace(frame, event, _arg):
    if event == 'line' and armed and frame.f_code.co_filename == sys.argv[0]:
        line = linecache.getline(sys.argv[0], frame.f_lineno).strip()
        name = frame.f_code.co_name
        if (name == 'main' and line == 'return 0') or (name == '<module>' and line.startswith('sys.exit(')):
            sys.settrace(None)
            builtins.print('SIGINT injected', file=sys.stderr, flush=True)
            signal.raise_signal(signal.SIGINT)
    return trace

sys.settrace(trace)
runpy.run_path(sys.argv[0], run_name='__main__', init_globals={'print': arm_after_success})
'''
    result = run([PY, '-I', '-B', '-X', 'utf8', '-c', child, scripts / 'timecheck.py',
                  source, '--fix', final, '--fps', '25'])
    assert result.returncode == 0 and 'SIGINT injected' in result.stderr, (result.returncode, result.stderr)
    assert hashes(final) == hashes(source)


def interrupt_after_mkstemp(scripts, directory, deferred=True):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    module = main.__globals__
    source, final = (directory / f'{name}.mkv' for name in ('source', 'fixed'))
    late_video(source, count=6)
    created = []
    mkstemp = tempfile.mkstemp
    def tracked(*args, **kwargs):
        result = mkstemp(*args, **kwargs)
        created.append(result)
        signal.raise_signal(signal.SIGINT)
        return result

    guard = module['defer_temp_interrupt'] if deferred else nullcontext
    with patch.dict(module, defer_temp_interrupt=guard), patch.object(tempfile, 'mkstemp', tracked):
        status, output = invoke_main(main, source, final)
    descriptor, name = created[0]
    try:
        os.fstat(descriptor)
    except OSError:
        descriptor_open = False
    else:
        descriptor_open = True
        os.close(descriptor)
    assert status == 2 and 'interrupted' in output and not final.exists(), (status, output)
    leaked = Path(name).is_file()
    if leaked:
        Path(name).unlink()
    assert (descriptor_open, leaked) == (not deferred, not deferred), (descriptor_open, leaked)


def ebml_elements(data, start, end):
    while start < end:
        length = 9 - data[start].bit_length()
        size = start + length
        label = data[start:size]
        length = 9 - data[size].bit_length()
        cap = (1 << (7 * length)) - 1
        value = int.from_bytes(data[size:size + length], 'big') & cap
        payload = size + length
        yield label, start, size, payload, end if value == cap else payload + value, value == cap
        start = end if value == cap else payload + value


def ebml_size(length, size):
    assert size < (1 << (7 * length)) - 1
    return (size | (1 << (7 * length))).to_bytes(length, 'big')


def explicit_last_duration(path, duration):
    data = path.read_bytes()
    segment = next(el for el in ebml_elements(data, 0, len(data)) if el[0] == bytes.fromhex('18538067'))
    cluster = [el for el in ebml_elements(data, segment[3], segment[4])
               if el[0] == bytes.fromhex('1f43b675')][-1]
    block = [el for el in ebml_elements(data, cluster[3], cluster[4]) if el[0] == b'\xa3'][-1]
    payload = bytearray(data[block[3]:block[4]])
    payload[3] &= 0x7f  # SimpleBlock keyframe flag is reserved in Block.
    children = b'\xa1' + ebml_size(block[3] - block[2], len(payload)) + payload
    children += bytes((0x9b, 0x81, duration))
    group = b'\xa0' + ebml_size(2, len(children)) + children
    growth = len(group) - (block[4] - block[1])
    patched = bytearray(data[:block[1]] + group + data[block[4]:])
    for el in (cluster, segment):
        if not el[5]:
            patched[el[2]:el[3]] = ebml_size(el[3] - el[2], el[4] - el[3] + growth)
    path.write_bytes(patched)


def fractional_explicit(scripts, directory):
    main = runpy.run_path(str(scripts / 'timecheck.py'))['main']
    module = main.__globals__
    real_encode = module['encode_copy']
    source, final, live = (directory / f'{n}.mkv' for n in ('source', 'fixed', 'live'))
    late_video(source, count=6, rate='60000/1001')
    def explicit(cmd, temp, unknown_range):
        result, logs = real_encode(cmd, temp, unknown_range)
        assert result == 0, logs
        ffmpeg('-i', temp, '-c', 'copy', '-live', '1', live)
        explicit_last_duration(live, 17)
        last = frames(live, 'pts,duration')[-1]
        assert last == {'pts': 83, 'duration': 17} and hashes(live) == hashes(temp), last
        os.replace(live, temp)
        return result, logs

    with patch.dict(module, encode_copy=explicit):
        status, output = invoke_main(main, source, final, '60000/1001')
    assert status == 0 and hashes(final) == hashes(source), (status, output)


def fractional_end(scripts, directory):
    source, final = (directory / f'{name}.mkv' for name in ('source', 'fixed'))
    late_video(source, count=6, rate='60000/1001')
    result = fix(scripts, source, final, '60000/1001')
    assert result.returncode == 0, (result.stdout, result.stderr)
    last = frames(final, 'pts,duration')[-1]
    period = Fraction(1000 * 1001, 60000)
    rounded_end = int(6 * period + Fraction(1, 2))
    assert last['pts'] == int(5 * period + Fraction(1, 2))
    assert last['pts'] + last['duration'] in (rounded_end, last['pts'] + int(period)), last


def supported_format(scripts, directory, codec, pix_fmt):
    source, final = (directory / f'{name}.mkv' for name in ('source', 'fixed'))
    pattern = 'testsrc' if pix_fmt == 'bgr0' else 'testsrc2'
    ffmpeg('-f', 'lavfi', '-i', f'{pattern}=s=64x48:r=25', '-frames:v', '6', '-c:v', codec,
           '-pix_fmt', pix_fmt, '-output_ts_offset', '1', source)
    result = fix(scripts, source, final)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert hashes(final) == hashes(source) and {row['pix_fmt'] for row in frames(final, 'pix_fmt')} == {pix_fmt}


def work_folder_examples(scripts, directory):
    reference = (scripts.parent / 'reference.md').read_text(encoding='utf-8')
    work = directory / 'work with spaces'
    work.mkdir()
    video = work / 'src.mkv'
    ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25', '-frames:v', '20', '-c:v', 'ffv1', video)
    lines = reference.splitlines()
    commands = [next(line for line in lines if line.startswith('Set-Location '))]
    for entry in ('cuts.py', 'darktrans.py', 'motion.py', 'shotsheet.py'):
        line = next(line for line in lines if line.startswith('& $py') and f'"$sk\\{entry}"' in line)
        commands.append(line.replace('[--duration <report end in seconds>]', '').split(' #', 1)[0].rstrip())
        commands.append('if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }')
        if entry == 'cuts.py':
            commands.append(next(line.split(chr(96))[1] for line in lines if line.startswith('- Brightness:')))
    script = directory / 'examples.ps1'
    shim = directory / 'python with spaces.cmd'
    shim.write_text(f'@"{PY}" -B %*\n', encoding='utf-8')
    script.write_text('\n'.join(["$ErrorActionPreference = 'Stop'", f"$py = '{shim}'", f"$sk = '{scripts}'",
                                 f"$video = '{video}'", *commands]).replace('<W>', str(work)), encoding='utf-8-sig')
    result = run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script])
    assert result.returncode == 0, (result.stdout[-800:], result.stderr[-800:])
    assert all((work / leaf).is_file() for leaf in ('cuts.json', 'darktrans.json', 'motion.csv', 'shotlist_0.2.csv'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scripts', type=Path)
    parser.add_argument('case', nargs='*')
    args = parser.parse_args()
    cases = [
        *((f'alpha_{mode}', alpha, (mode,)) for mode in ('one', 'zero', 'untagged', 'native', 'vp8', 'tracks')),
        ('afd', afd, ()), ('unordered_metadata', unordered_metadata, ()),
        *((f'hdr10_{mode}', hdr10_plus, (mode,)) for mode in ('repeated', 'unsupported', 'already_cfr')),
        *((f'icc_{mode}', icc_profile, (mode,)) for mode in ('compare', 'unsupported')),
        *((kind, switched_metadata, (kind,)) for kind in ('chroma', 'maxcll', 'mastering')),
        ('numeric_metadata', numeric_metadata, ()), ('stable_hdr', stable_hdr, ()), ('stable_hdr_split', stable_hdr, (True,)), ('encoder_drops_identical', encoder_drops_identical, ()),
        *((f'last_duration_{n}', shortened_or_extended_copy, (n,)) for n in (20, 80)),
        *((f'middle_duration_{n}', shortened_or_extended_copy, (n, 2)) for n in (1, 160)),
        *((f'commit_{kind}', commit_boundary, (kind,)) for kind in ('interrupt', 'broken_pipe')),
        *((f'cli_pipe_{when}', closed_cli_pipe, (when,)) for when in ('before', 'after')),
        ('cli_interrupt_after_commit', cli_interrupt_after_commit, ()),
        ('interrupt_after_mkstemp', interrupt_after_mkstemp, ()),
        ('interrupt_after_mkstemp_without_deferral', interrupt_after_mkstemp, (False,)),
        ('fractional_end', fractional_end, ()), ('fractional_explicit', fractional_explicit, ()), ('work_folder_examples', work_folder_examples, ()),
        *((f'normal_{codec}', supported_format, (codec, fmt)) for codec, fmt in
          (('libx264', 'yuv420p'), ('libx265', 'yuv420p10le'), ('libvpx-vp9', 'yuv420p'),
           ('libaom-av1', 'yuv420p'), ('prores_ks', 'yuv422p10le'), ('ffv1', 'bgr0'))),
    ]
    failed = passed = 0
    for name, function, extra in cases:
        if args.case and name not in args.case:
            continue
        with tempfile.TemporaryDirectory(prefix='vb-fix-verification-') as temp:
            try:
                function(args.scripts.resolve(), Path(temp), *extra)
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

